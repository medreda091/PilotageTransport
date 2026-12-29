"""Tests du classement des gares de destination par retard moyen."""

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path

from app.api import make_handler
from app.dashboard import render_dashboard
from app.etl import run_pipeline
from app.kpi import compute_kpis
from app.stations import format_ranking, main, station_ranking


class TestClassementGares(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "test.db"
        run_pipeline(cls.db, Path(cls.tmp.name) / "brutes")
        cls.kpis = compute_kpis(cls.db)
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

    def test_six_gares_de_destination_classees(self):
        # Les faits ne portent que l'origine et la destination : seuls les
        # six terminus des lignes ont une heure d'arrivée à classer.
        stations = self.kpis["par_gare"]
        self.assertEqual(len(stations), 6)
        self.assertEqual([s["rang"] for s in stations], [1, 2, 3, 4, 5, 6])
        self.assertTrue(all(s["zone"] for s in stations))

    def test_classe_par_retard_moyen_decroissant(self):
        stations = self.kpis["par_gare"]
        means = [s["retard_moyen_min"] for s in stations]
        self.assertEqual(means, sorted(means, reverse=True))
        self.assertEqual(stations[0]["station_name"], "Cimes Hautes")
        self.assertGreater(stations[0]["retard_moyen_min"],
                           2 * stations[1]["retard_moyen_min"])
        self.assertEqual(stations[-1]["station_name"], "Port-Neuf")

    def test_volumes_reconcilies_avec_le_global(self):
        stations = self.kpis["par_gare"]
        global_kpi = self.kpis["global"]
        self.assertEqual(sum(s["circulations"] for s in stations),
                         global_kpi["circulations"])
        self.assertEqual(sum(s["voyageurs"] for s in stations),
                         global_kpi["voyageurs"])
        self.assertEqual(sum(s["suppressions"] for s in stations),
                         global_kpi["suppressions"])
        shares = sum(s["part_arrivees_tres_en_retard_pct"] for s in stations)
        self.assertAlmostEqual(shares, 100.0, delta=0.5)
        # L'écart est mesuré contre le retard moyen du périmètre.
        for station in stations:
            self.assertAlmostEqual(
                station["ecart_retard_moyen_min"],
                station["retard_moyen_min"] - global_kpi["retard_moyen_min"],
                delta=0.11,
            )

    def test_gares_les_plus_touchees_coherentes(self):
        worst = self.kpis["gares_les_plus_touchees"]
        self.assertEqual(len(worst), 5)
        self.assertEqual(worst[0]["station_name"], "Cimes Hautes")
        counts = [s["arrivees_tres_en_retard"] for s in worst]
        self.assertEqual(counts, sorted(counts, reverse=True))

    def test_filtre_par_ligne_une_seule_gare(self):
        stations = compute_kpis(self.db, line="L4")["par_gare"]
        self.assertEqual(len(stations), 1)
        self.assertEqual(stations[0]["station_name"], "Cimes Hautes")
        self.assertEqual(stations[0]["ecart_retard_moyen_min"], 0.0)
        self.assertEqual(
            stations[0]["part_arrivees_tres_en_retard_pct"], 100.0)

    def test_filtre_par_mois(self):
        kpis = compute_kpis(self.db, month=5)
        self.assertEqual(len(kpis["par_gare"]), 6)
        self.assertEqual(
            sum(s["circulations"] for s in kpis["par_gare"]),
            kpis["global"]["circulations"],
        )
        self.assertEqual(kpis["par_gare"][0]["station_name"], "Cimes Hautes")
        self.assertGreater(kpis["par_gare"][0]["retard_moyen_min"],
                           self.kpis["par_gare"][0]["retard_moyen_min"])

    def test_limite_et_limite_invalide(self):
        ranking = station_ranking(self.db, limit=3)
        self.assertEqual(len(ranking["classement"]), 3)
        self.assertEqual(ranking["gares_classees"], 6)
        self.assertEqual(ranking["classement"][0]["station_name"],
                         "Cimes Hautes")
        with self.assertRaises(ValueError):
            station_ranking(self.db, limit=0)
        with self.assertRaises(ValueError):
            station_ranking(self.db, line="L9")

    def test_texte_et_ligne_de_commande(self):
        text = format_ranking(station_ranking(self.db))
        self.assertIn("1. Cimes Hautes (Montagne)", text)
        self.assertIn("retard moyen 11,7 min", text)
        self.assertIn("Lecture : Cimes Hautes", text)
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--base", str(self.db), "--mois", "5",
                         "--limite", "2"])
        self.assertEqual(code, 0)
        self.assertIn("mai 2026", output.getvalue())
        self.assertNotIn("3. ", output.getvalue())

    def test_api_kpi_gares(self):
        status, payload = self.get_json("/kpi/gares")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload), 6)
        self.assertEqual(payload[0]["station_name"], "Cimes Hautes")
        self.assertEqual(payload[0]["rang"], 1)
        status, payload = self.get_json("/kpi/gares?ligne=L4&mois=5")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["circulations"], 602)
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.get_json("/kpi/gares?ligne=L9")
        self.assertEqual(context.exception.code, 400)

    def test_dashboard_affiche_le_classement(self):
        page = render_dashboard(self.kpis)
        self.assertIn(
            "Classement des gares de destination par retard moyen", page)
        self.assertIn("Cimes Hautes (Montagne)", page)
        self.assertIn("Seules les gares de destination sont classées", page)
        self.assertIn("/kpi/gares", page)


if __name__ == "__main__":
    unittest.main()
