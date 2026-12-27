"""Tests du journal des incidents du flux simulé."""

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from app.api import make_handler
from app.etl import run_pipeline
from app.incidents import build_incidents, incidents_snapshot

# Même journée de référence que le flux et les alertes : la plus
# dégradée du printemps.
JOUR = "2026-06-17"


def _event(clock, line="L1", delay=20, cause="Cause A", passengers=100,
           cancelled=False, ident=1):
    return {
        "heure_evenement": f"{JOUR}T{clock}",
        "type": "suppression" if cancelled else "arrivee",
        "circulation_id": ident,
        "ligne": line,
        "ligne_libelle": f"Ligne {line}",
        "retard_min": None if cancelled else delay,
        "cause": cause,
        "voyageurs": 0 if cancelled else passengers,
    }


class TestRegroupementSynthetique(unittest.TestCase):
    def test_episode_meme_ligne_a_60_minutes(self):
        events = [
            _event("08:00", delay=20, ident=1),
            _event("09:00", delay=40, cause="Cause B", ident=2),
            # 61 minutes après le dernier événement : nouvel incident.
            _event("10:01", delay=16, ident=3),
            # Autre ligne au même moment : incident séparé.
            _event("08:30", line="L2", delay=18, ident=4),
            # Sous le seuil de 15 minutes : pas un événement dégradé.
            _event("08:10", delay=14, ident=5),
        ]
        events.sort(key=lambda e: e["heure_evenement"])
        result = build_incidents(events, JOUR, "12:00")
        self.assertEqual(result["synthese"]["incidents"], 3)
        first = result["incidents"][0]
        self.assertEqual(first["id"], "INC-20260617-01")
        self.assertEqual(first["circulations_touchees"], 2)
        self.assertEqual(first["duree_min"], 60)
        # Cause dominante : celle des minutes perdues (40 contre 20).
        self.assertEqual(first["cause_dominante"], "Cause B")
        self.assertEqual(first["retard_max_min"], 40)
        self.assertEqual(first["voyageurs_touches"], 200)
        self.assertEqual(first["statut"], "clos")

    def test_suppressions_et_gravite(self):
        events = [
            _event("17:46", line="L6", cancelled=True, ident=1),
            _event("18:21", line="L6", cancelled=True, ident=2),
            _event("18:25", line="L1", delay=15, ident=3),
        ]
        result = build_incidents(events, JOUR, "18:30")
        major, minor = result["incidents"]
        self.assertEqual(major["gravite"], "majeure")  # deux suppressions
        self.assertEqual(major["suppressions"], 2)
        self.assertEqual(major["retard_max_min"], 0)
        self.assertEqual(major["statut"], "en cours")
        self.assertEqual(minor["gravite"], "mineure")
        self.assertEqual(result["synthese"]["en_cours"], 2)
        self.assertEqual(result["synthese"]["suppressions"], 2)

    def test_heure_simulee_borne_le_journal(self):
        events = [_event("08:00", ident=1), _event("20:00", delay=50, ident=2)]
        result = build_incidents(events, JOUR, "12:00")
        self.assertEqual(result["synthese"]["incidents"], 1)
        self.assertEqual(result["incidents"][0]["fin"], "08:00")


class TestJournalJourneeDegradee(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "test.db"
        run_pipeline(cls.db, Path(cls.tmp.name) / "brutes")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_synthese_a_18h30(self):
        result = incidents_snapshot(self.db, JOUR, "18:30")
        summary = result["synthese"]
        self.assertEqual(summary["incidents"], 21)
        self.assertEqual(summary["en_cours"], 3)
        self.assertEqual(summary["clos"], 18)
        # Cohérent avec le flux à la même heure : 25 arrivées à
        # 15 minutes et plus, 5 suppressions.
        self.assertEqual(summary["circulations_touchees"], 30)
        self.assertEqual(summary["suppressions"], 5)
        self.assertEqual(summary["voyageurs_touches"], 8082)
        self.assertEqual(sum(summary["incidents_par_ligne"].values()), 21)

    def test_incidents_en_cours_a_18h30(self):
        result = incidents_snapshot(self.db, JOUR, "18:30")
        ongoing = [i for i in result["incidents"] if i["statut"] == "en cours"]
        self.assertEqual([i["ligne"] for i in ongoing], ["L5", "L1", "L6"])
        last = ongoing[-1]
        self.assertEqual(last["id"], "INC-20260617-21")
        self.assertEqual(last["suppressions"], 2)
        self.assertEqual(last["cause_dominante"],
                         "Incident externe sur les voies")
        self.assertEqual(last["gravite"], "majeure")

    def test_plus_gros_episode_du_matin(self):
        result = incidents_snapshot(self.db, JOUR, "18:30")
        biggest = max(result["incidents"],
                      key=lambda i: i["circulations_touchees"])
        self.assertEqual(biggest["ligne"], "L6")
        self.assertEqual((biggest["debut"], biggest["fin"]),
                         ("08:50", "10:54"))
        self.assertEqual(biggest["circulations_touchees"], 4)
        self.assertEqual(biggest["retard_max_min"], 103)

    def test_jour_et_heure_invalides(self):
        for day, clock in (("2026-07-01", "18:30"), (JOUR, "25:00")):
            with self.assertRaises(ValueError, msg=f"{day} {clock}"):
                incidents_snapshot(self.db, day, clock)


class TestApiIncidents(unittest.TestCase):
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

    def test_flux_incidents(self):
        status, payload = self.get_json(
            f"/flux/incidents?jour={JOUR}&heure=18:30")
        self.assertEqual(status, 200)
        self.assertEqual(payload["synthese"]["incidents"], 21)
        self.assertEqual(payload["synthese"]["en_cours"], 3)
        self.assertEqual(len(payload["incidents"]), 21)

    def test_flux_incidents_invalide_400(self):
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.get_json("/flux/incidents?jour=2026-07-01")
        self.assertEqual(context.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
