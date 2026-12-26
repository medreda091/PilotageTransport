"""Tests des alertes de seuil sur la régularité horaire."""

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from app.alerts import alerts_snapshot, evaluate_alerts
from app.api import make_handler
from app.etl import run_pipeline

# Même journée de référence que le flux simulé : la plus dégradée du
# printemps, le réseau passe sous le seuil critique dès le matin.
JOUR = "2026-06-17"


def _events(day, spec):
    """Événements synthétiques : spec = [(heure, nombre, retard_min)]."""
    events = []
    ident = 0
    for hour, count, delay in spec:
        for index in range(count):
            ident += 1
            events.append({
                "heure_evenement": f"{day}T{hour:02d}:{index:02d}",
                "type": "arrivee",
                "circulation_id": ident,
                "ligne": "L1",
                "ligne_libelle": "Ligne de test",
                "retard_min": delay,
                "voyageurs": 100,
            })
    return events


class TestAlertesSynthetiques(unittest.TestCase):
    def test_declenchement_unique_puis_resolution(self):
        # Trois heures fluides, trois heures dégradées, retour au calme :
        # une seule alerte réseau, pas de répétition chaque heure.
        spec = [(6, 20, 0), (7, 20, 0), (8, 20, 0),
                (9, 20, 20), (10, 20, 20), (11, 20, 20),
                (12, 20, 0), (13, 20, 0), (14, 20, 0)]
        result = evaluate_alerts(_events(JOUR, spec), JOUR, "15:00")
        network = [a for a in result["alertes_declenchees"]
                   if a["perimetre"] == "reseau"]
        self.assertEqual(len(network), 1)
        self.assertEqual(network[0]["niveau"], "critique")
        self.assertEqual(network[0]["declenchee_a"], "11:00")
        # Fenêtre 14 h-15 h revenue au calme : plus rien d'actif.
        self.assertEqual(result["alertes_actives"], [])

    def test_echantillon_trop_petit_pas_d_alerte(self):
        # 10 arrivées très en retard : sous le minimum réseau (15) et
        # ligne (4 assurées par fenêtre, ici une seule ligne mais la
        # fenêtre réseau reste trop petite pour conclure côté réseau).
        result = evaluate_alerts(_events(JOUR, [(6, 3, 30)]), JOUR, "09:00")
        self.assertEqual(result["alertes_declenchees"], [])
        self.assertEqual(result["alertes_actives"], [])


class TestAlertesJourneeDegradee(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "test.db"
        run_pipeline(cls.db, Path(cls.tmp.name) / "brutes")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_seuils_et_evaluations(self):
        result = alerts_snapshot(self.db, JOUR, "18:30")
        self.assertEqual(result["seuils"]["vigilance_pct"], 60.0)
        self.assertEqual(result["seuils"]["critique_pct"], 50.0)
        self.assertEqual(result["seuils"]["fenetre_heures"], 3)
        self.assertEqual(result["evaluations"], 13)  # 6 h à 18 h
        self.assertEqual(result["derniere_evaluation"], "18:00")

    def test_reseau_critique_des_le_matin_sans_repetition(self):
        result = alerts_snapshot(self.db, JOUR, "18:30")
        network = [a for a in result["alertes_declenchees"]
                    if a["perimetre"] == "reseau"]
        # Critique à 9 h (35,0 % sur 6 h-9 h), retour en vigilance à
        # midi, nouvelle escalade critique à 13 h : deux émissions,
        # pas une par heure.
        self.assertEqual([a["declenchee_a"] for a in network],
                         ["09:00", "13:00"])
        self.assertEqual(network[0]["regularite_5min_pct"], 35.0)
        self.assertEqual(network[0]["fenetre"], "06:00-09:00")
        self.assertEqual(network[0]["circulations_assurees"], 20)
        self.assertIn("35,0 %", network[0]["message"])

    def test_escalade_vigilance_vers_critique(self):
        result = alerts_snapshot(self.db, JOUR, "18:30")
        nord = [a for a in result["alertes_declenchees"]
                if a["perimetre"] == "L5"]
        self.assertEqual([(a["declenchee_a"], a["niveau"]) for a in nord],
                         [("13:00", "vigilance"), ("14:00", "critique")])

    def test_alertes_actives_a_18h30(self):
        result = alerts_snapshot(self.db, JOUR, "18:30")
        active = {a["perimetre"]: a for a in result["alertes_actives"]}
        self.assertEqual(set(active), {"reseau", "L3", "L4", "L5"})
        self.assertEqual(active["reseau"]["niveau"], "vigilance")
        self.assertEqual(active["reseau"]["regularite_5min_pct"], 54.2)
        self.assertEqual(active["reseau"]["depuis"], "09:00")
        self.assertEqual(active["L4"]["niveau"], "vigilance")
        self.assertEqual(active["L4"]["regularite_5min_pct"], 50.0)
        self.assertEqual(active["L5"]["niveau"], "critique")
        self.assertEqual(len(result["alertes_declenchees"]), 14)

    def test_avant_echantillon_suffisant(self):
        result = alerts_snapshot(self.db, JOUR, "08:00")
        self.assertEqual(result["alertes_declenchees"], [])
        self.assertEqual(result["alertes_actives"], [])

    def test_jour_et_heure_invalides(self):
        for day, clock in (("2026-07-01", "18:30"), (JOUR, "25:00"),
                           (JOUR, "18h30")):
            with self.assertRaises(ValueError, msg=f"{day} {clock}"):
                alerts_snapshot(self.db, day, clock)


class TestApiAlertes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "test.db"
        run_pipeline(cls.db, Path(cls.tmp.name) / "brutes")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0),
                                         make_handler(cls.db))
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def get_json(self, path):
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}{path}") as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_flux_alertes(self):
        status, payload = self.get_json(
            f"/flux/alertes?jour={JOUR}&heure=18:30")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["alertes_actives"]), 4)
        self.assertEqual(len(payload["alertes_declenchees"]), 14)

    def test_flux_alertes_invalide_400(self):
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.get_json("/flux/alertes?jour=2026-07-01")
        self.assertEqual(context.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
