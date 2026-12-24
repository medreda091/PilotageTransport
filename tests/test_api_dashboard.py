"""Tests de l'API REST et du tableau de bord statique."""

import json
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from app.api import list_circulations, make_handler
from app.dashboard import render_dashboard
from app.etl import run_pipeline
from app.kpi import compute_kpis


class TestApiEtDashboard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "test.db"
        run_pipeline(cls.db, Path(cls.tmp.name) / "brutes")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.db))
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def get_json(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}") as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def get_text(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}") as response:
            return response.status, response.read().decode("utf-8")

    def test_health(self):
        status, payload = self.get_json("/health")
        self.assertEqual(status, 200)
        self.assertEqual(payload["statut"], "ok")

    def test_kpi_global(self):
        status, payload = self.get_json("/kpi")
        self.assertEqual(status, 200)
        self.assertIn("regularite_5min_pct", payload["global"])
        self.assertIn("Ligne des Cimes", payload["insight"])

    def test_kpi_lignes(self):
        status, payload = self.get_json("/kpi/lignes")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload), 6)

    def test_circulations_filtrees(self):
        rows = list_circulations(self.db, line="L4", min_delay=30, limit=10)
        self.assertTrue(rows)
        self.assertTrue(all(r["line_code"] == "L4" for r in rows))
        self.assertTrue(all(r["delay_minutes"] >= 30 for r in rows))

    def test_route_inconnue_404(self):
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.get_json("/route-inconnue")
        self.assertEqual(context.exception.code, 404)

    def test_kpi_filtre_par_ligne_et_mois(self):
        status, payload = self.get_json("/kpi?ligne=L4&mois=5")
        self.assertEqual(status, 200)
        expected = compute_kpis(self.db, line="L4", month=5)["global"]
        self.assertEqual(payload["global"], expected)
        self.assertEqual(payload["filtres"]["ligne"], "L4")
        self.assertEqual(payload["filtres"]["mois"], 5)
        self.assertIn("mai 2026", payload["insight"])

    def test_kpi_lignes_filtre_par_mois(self):
        status, payload = self.get_json("/kpi/lignes?mois=5")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload), 6)
        month = compute_kpis(self.db, month=5)["global"]
        self.assertEqual(sum(l["circulations"] for l in payload),
                         month["circulations"])

    def test_filtre_invalide_400(self):
        for path in ("/kpi?ligne=L9", "/kpi?mois=abc", "/kpi?mois=9",
                     "/?ligne=L9"):
            with self.assertRaises(urllib.error.HTTPError) as context:
                self.get_json(path)
            self.assertEqual(context.exception.code, 400, path)

    def test_dashboard_filtre(self):
        status, page = self.get_text("/?ligne=L4&mois=5")
        self.assertEqual(status, 200)
        self.assertIn('name="ligne"', page)
        self.assertIn('name="mois"', page)
        self.assertIn('value="L4" selected', page)
        self.assertIn('value="5" selected', page)
        self.assertIn("L4 · Ligne des Cimes · mai 2026", page)
        self.assertIn("Lecture du périmètre filtré", page)
        self.assertIn("Réinitialiser les filtres", page)

    def test_dashboard_html_contient_les_kpi(self):
        page = render_dashboard(compute_kpis(self.db))
        self.assertIn("Régularité à 5 minutes par ligne", page)
        self.assertIn("Ligne des Cimes", page)
        self.assertIn("<svg", page)
        self.assertIn("Toutes les lignes", page)
        self.assertIn("Tous les mois", page)


if __name__ == "__main__":
    unittest.main()
