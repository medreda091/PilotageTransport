"""Tests des prévisions de retard par ligne et par tranche horaire."""

import io
import json
import sqlite3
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
from app.forecast import delay_forecast, format_forecast, main, slot_for_hour
from app.kpi import compute_kpis


class TestPrevisionsRetard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "test.db"
        run_pipeline(cls.db, Path(cls.tmp.name) / "brutes")
        cls.kpis = compute_kpis(cls.db)
        cls.forecast = delay_forecast(cls.db)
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

    def test_tranches_horaires_sur_les_pointes_du_projet(self):
        self.assertEqual(slot_for_hour(5), "debut_service")
        self.assertEqual(slot_for_hour(7), "pointe_matin")
        self.assertEqual(slot_for_hour(8), "pointe_matin")
        self.assertEqual(slot_for_hour(12), "journee")
        self.assertEqual(slot_for_hour(17), "pointe_soir")
        self.assertEqual(slot_for_hour(18), "pointe_soir")
        self.assertEqual(slot_for_hour(22), "soiree")

    def test_horizon_sept_jours_suivant_les_donnees(self):
        forecast = self.forecast
        self.assertEqual(forecast["date_reference"], "2026-06-30")
        self.assertEqual(forecast["horizon"],
                         {"debut": "2026-07-01", "fin": "2026-07-07",
                          "jours": 7})
        # 6 lignes × 5 tranches, et le détail jour par jour.
        self.assertEqual(len(forecast["par_ligne_tranche"]), 30)
        self.assertEqual(len(forecast["previsions_journalieres"]), 210)
        dates = {entry["date"]
                 for entry in forecast["previsions_journalieres"]}
        self.assertEqual(len(dates), 7)
        # Les prévisions du tableau de bord sont les mêmes.
        self.assertEqual(self.kpis["previsions"]["horizon"],
                         forecast["horizon"])

    def test_cellule_la_plus_a_risque_ligne_des_cimes_en_pointe(self):
        cells = self.forecast["par_ligne_tranche"]
        riskiest = cells[0]
        self.assertEqual(riskiest["rang"], 1)
        self.assertEqual(riskiest["line_code"], "L4")
        self.assertEqual(riskiest["tranche_code"], "pointe_matin")
        self.assertGreater(riskiest["retard_moyen_prevu_min"], 18)
        self.assertLess(riskiest["retard_moyen_prevu_min"], 24)
        # Le niveau récent capte le décrochage : très au-dessus des
        # autres lignes, dont les prévisions restent sous 10 minutes.
        self.assertGreater(riskiest["niveau_recent_min"], 15)
        others = [cell for cell in cells if cell["line_code"] != "L4"]
        self.assertTrue(all(cell["retard_moyen_prevu_min"] < 10
                            for cell in others))
        # Classement décroissant, rangs enchaînés.
        values = [cell["retard_moyen_prevu_min"] for cell in cells]
        self.assertEqual(values, sorted(values, reverse=True))
        self.assertEqual([cell["rang"] for cell in cells],
                         list(range(1, 31)))

    def test_saisonnalite_horaire_pointe_au_dessus_de_la_journee(self):
        cells = {(cell["line_code"], cell["tranche_code"]): cell
                  for cell in self.forecast["par_ligne_tranche"]}
        for line in ("L1", "L2", "L3", "L4", "L5", "L6"):
            self.assertGreater(
                cells[(line, "pointe_matin")]["indice_tranche"],
                cells[(line, "journee")]["indice_tranche"],
            )
            self.assertGreater(
                cells[(line, "pointe_matin")]["retard_moyen_prevu_min"],
                cells[(line, "journee")]["retard_moyen_prevu_min"],
            )

    def test_formule_et_fourchettes_coherentes(self):
        for cell in self.forecast["par_ligne_tranche"]:
            # Prévision ≈ niveau × indice de tranche (l'indice du jour,
            # atténué, reste proche de 1 sur la semaine).
            base = cell["niveau_recent_min"] * cell["indice_tranche"]
            self.assertAlmostEqual(cell["retard_moyen_prevu_min"], base,
                                   delta=base * 0.05 + 0.2)
            self.assertLessEqual(cell["fourchette_basse_min"],
                                 cell["retard_moyen_prevu_min"])
            self.assertLessEqual(cell["retard_moyen_prevu_min"],
                                 cell["fourchette_haute_min"])
            self.assertGreaterEqual(cell["fourchette_basse_min"], 0)
            self.assertGreater(cell["circulations_saison"], 0)
        # Volumes de saison réconciliés : circulations assurées des
        # 84 derniers jours, comptées directement dans la base.
        connection = sqlite3.connect(self.db)
        try:
            expected = connection.execute(
                "SELECT COUNT(*) FROM fact_circulation "
                "WHERE cancelled = 0 AND date_key >= '2026-04-08'"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(
            sum(cell["circulations_saison"]
                for cell in self.forecast["par_ligne_tranche"]),
            expected,
        )

    def test_indice_du_jour_attenue(self):
        indices = {entry["indice_jour"]
                   for entry in self.forecast["previsions_journalieres"]}
        self.assertTrue(all(0.9 <= index <= 1.1 for index in indices))

    def test_retro_test_bat_la_moyenne_d_historique(self):
        validation = self.forecast["validation"]
        self.assertEqual(validation["debut_test"], "2026-06-17")
        self.assertEqual(validation["fin_test"], "2026-06-30")
        self.assertEqual(validation["cellules"], 30)
        self.assertGreater(validation["circulations_testees"], 1500)
        self.assertLess(validation["erreur_moyenne_absolue_min"],
                        validation["erreur_naif_historique_min"])
        self.assertGreater(validation["amelioration_vs_naif_pct"], 10)
        self.assertEqual(
            set(validation["erreur_par_ligne_min"]),
            {"L1", "L2", "L3", "L4", "L5", "L6"},
        )

    def test_filtre_ligne_horizon_et_valeurs_invalides(self):
        forecast = delay_forecast(self.db, line="L4", horizon_days=3)
        self.assertEqual(forecast["perimetre"], "L4 · Ligne des Cimes")
        self.assertEqual(forecast["horizon"]["fin"], "2026-07-03")
        self.assertEqual(len(forecast["par_ligne_tranche"]), 5)
        self.assertEqual(len(forecast["previsions_journalieres"]), 15)
        self.assertEqual(forecast["validation"]["cellules"], 5)
        # Le filtre mois, passé, ne change pas la prévision.
        self.assertEqual(
            compute_kpis(self.db, month=5)["previsions"]["par_ligne_tranche"],
            self.forecast["par_ligne_tranche"],
        )
        with self.assertRaises(ValueError):
            delay_forecast(self.db, line="L9")
        with self.assertRaises(ValueError):
            delay_forecast(self.db, horizon_days=0)
        with self.assertRaises(ValueError):
            delay_forecast(self.db, horizon_days=32)

    def test_texte_et_ligne_de_commande(self):
        text = format_forecast(self.forecast)
        self.assertIn("Prévisions de retard du 2026-07-01 au 2026-07-07",
                      text)
        self.assertIn("L4 · Ligne des Cimes", text)
        self.assertIn("cellule la plus à risque", text)
        self.assertIn("Validation en rétro-test du 2026-06-17", text)
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--base", str(self.db), "--ligne", "L4",
                         "--horizon", "2"])
        self.assertEqual(code, 0)
        self.assertIn("au 2026-07-02", output.getvalue())
        self.assertNotIn("Ligne du Littoral", output.getvalue())

    def test_api_kpi_previsions(self):
        status, payload = self.get_json("/kpi/previsions")
        self.assertEqual(status, 200)
        self.assertEqual(payload["horizon"]["debut"], "2026-07-01")
        self.assertEqual(len(payload["par_ligne_tranche"]), 30)
        self.assertEqual(
            payload["synthese"]["cellule_la_plus_a_risque"]["line_code"],
            "L4",
        )
        status, payload = self.get_json("/kpi/previsions?ligne=L4&horizon=2")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["previsions_journalieres"]), 10)
        for path in ("/kpi/previsions?ligne=L9",
                     "/kpi/previsions?horizon=0",
                     "/kpi/previsions?horizon=abc"):
            with self.assertRaises(urllib.error.HTTPError) as context:
                self.get_json(path)
            self.assertEqual(context.exception.code, 400, path)

    def test_dashboard_affiche_les_previsions(self):
        page = render_dashboard(self.kpis)
        self.assertIn(
            "Prévisions de retard par ligne et par tranche horaire", page)
        self.assertIn("cellule la plus à risque", page)
        self.assertIn("Pointe du matin (7 h-9 h)", page)
        self.assertIn("/kpi/previsions", page)
        self.assertIn('class="risque"', page)
        line_page = render_dashboard(compute_kpis(self.db, line="L4"))
        self.assertIn("Prévisions de retard", line_page)
        self.assertIn("L4 · Ligne des Cimes", line_page)


if __name__ == "__main__":
    unittest.main()
