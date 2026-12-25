"""Tests du flux temps réel simulé (rejeu minute par minute)."""

import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from app.api import make_handler
from app.etl import run_pipeline
from app.realtime import (
    hourly_checkpoints,
    load_day_events,
    parse_clock,
    received_events,
    snapshot,
)

# Journée de référence : la plus dégradée du printemps dans les données
# simulées (régularité finale sous les 50 %, Ligne des Cimes touchée).
JOUR = "2026-06-17"


class TestFluxTempsReel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "test.db"
        run_pipeline(cls.db, Path(cls.tmp.name) / "brutes")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_evenements_tries_et_types(self):
        day, events = load_day_events(self.db, JOUR)
        self.assertEqual(day, JOUR)
        self.assertEqual(len(events), 164)
        stamps = [event["heure_evenement"] for event in events]
        self.assertEqual(stamps, sorted(stamps))
        for event in events:
            if event["type"] == "suppression":
                # Annoncée au départ prévu, jamais d'arrivée réelle.
                self.assertEqual(event["heure_evenement"],
                                 event["depart_prevu"])
                self.assertIsNone(event["arrivee_reelle"])
            else:
                self.assertEqual(event["heure_evenement"],
                                 event["arrivee_reelle"])

    def test_jour_par_defaut_derniere_journee(self):
        day, _events = load_day_events(self.db)
        self.assertEqual(day, "2026-06-30")

    def test_etat_a_heure_simulee(self):
        state = snapshot(self.db, JOUR, "18:30")
        self.assertEqual(state["jour"], JOUR)
        self.assertEqual(state["heure_simulee"], "18:30")
        self.assertEqual(state["evenements_recus"], 111)
        self.assertEqual(state["circulations_prevues_jour"], 164)
        self.assertEqual(state["circulations_restantes"], 53)
        self.assertEqual(state["global"]["circulations"], 111)
        self.assertEqual(state["global"]["regularite_5min_pct"], 46.2)
        self.assertEqual(state["global"]["suppressions"], 5)
        self.assertEqual(state["arrivees_tres_en_retard"], 25)
        self.assertEqual(len(state["derniers_evenements"]), 10)
        self.assertTrue(
            all(event["heure_evenement"] <= f"{JOUR}T18:30"
                for event in state["derniers_evenements"])
        )
        # Détail par ligne : les six lignes, total réconcilié.
        self.assertEqual(len(state["par_ligne"]), 6)
        self.assertEqual(
            sum(line["circulations"] for line in state["par_ligne"]), 111
        )

    def test_etat_avant_debut_de_service(self):
        state = snapshot(self.db, JOUR, "04:00")
        self.assertEqual(state["evenements_recus"], 0)
        self.assertEqual(state["global"]["circulations"], 0)
        self.assertEqual(state["par_ligne"], [])
        self.assertEqual(state["derniers_evenements"], [])

    def test_rejeu_croit_avec_heure(self):
        counts = [
            snapshot(self.db, JOUR, clock)["evenements_recus"]
            for clock in ("08:30", "12:00", "18:30", "23:59")
        ]
        self.assertEqual(counts, sorted(counts))
        self.assertLess(counts[0], counts[-1])

    def test_fin_de_journee_reconcilie_avec_la_base(self):
        # À 23 h 59, il ne reste que les arrivées après minuit ; les
        # indicateurs doivent porter sur exactement les événements reçus.
        state = snapshot(self.db, JOUR, "23:59")
        connection = sqlite3.connect(self.db)
        try:
            expected = connection.execute(
                "SELECT COUNT(*) FROM fact_circulation WHERE date_key = ? "
                "AND COALESCE(actual_arrival, planned_departure) <= ?",
                (JOUR, f"{JOUR}T23:59"),
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(state["evenements_recus"], expected)
        self.assertEqual(
            state["evenements_recus"] + state["circulations_restantes"], 164
        )

    def test_points_horaires(self):
        checkpoints = hourly_checkpoints(self.db, JOUR)
        self.assertEqual(len(checkpoints), 18)  # 6 h à 23 h
        counts = [point["evenements_recus"] for point in checkpoints]
        self.assertEqual(counts, sorted(counts))
        self.assertEqual(checkpoints[-1]["heure_simulee"], "23:00")

    def test_derniers_evenements_recus(self):
        events = received_events(self.db, JOUR, "18:30", limit=5)
        self.assertEqual(len(events), 5)
        stamps = [event["heure_evenement"] for event in events]
        self.assertEqual(stamps, sorted(stamps, reverse=True))
        self.assertTrue(all(stamp <= f"{JOUR}T18:30" for stamp in stamps))

    def test_jour_et_heure_invalides(self):
        for day, clock in (("2026-13-01", "18:30"), ("17/06/2026", "18:30"),
                           ("2026-07-01", "18:30"), ("2025-12-31", "18:30"),
                           (JOUR, "25:00"), (JOUR, "18h30"),
                           (JOUR, "18:30:15")):
            with self.assertRaises(ValueError, msg=f"{day} {clock}"):
                snapshot(self.db, day, clock)
        with self.assertRaises(ValueError):
            parse_clock(JOUR, "")


class TestApiFlux(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "test.db"
        run_pipeline(cls.db, Path(cls.tmp.name) / "brutes")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.db))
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

    def test_flux_etat(self):
        status, payload = self.get_json(f"/flux?jour={JOUR}&heure=18:30")
        self.assertEqual(status, 200)
        self.assertEqual(payload["evenements_recus"], 111)
        self.assertEqual(payload["global"]["regularite_5min_pct"], 46.2)

    def test_flux_par_defaut(self):
        status, payload = self.get_json("/flux")
        self.assertEqual(status, 200)
        self.assertEqual(payload["jour"], "2026-06-30")
        self.assertEqual(payload["heure_simulee"], "18:30")

    def test_flux_evenements(self):
        status, payload = self.get_json(
            f"/flux/evenements?jour={JOUR}&heure=12:00&limite=3")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload), 3)
        self.assertIn(payload[0]["type"], ("arrivee", "suppression"))

    def test_flux_invalide_400(self):
        for path in ("/flux?jour=2026-07-01", "/flux?heure=25:00",
                     "/flux/evenements?limite=abc"):
            with self.assertRaises(urllib.error.HTTPError) as context:
                self.get_json(path)
            self.assertEqual(context.exception.code, 400, path)


if __name__ == "__main__":
    unittest.main()
