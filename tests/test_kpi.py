"""Tests des indicateurs métier sur le jeu de démonstration complet."""

import tempfile
import unittest
from pathlib import Path

from app.etl import run_pipeline
from app.kpi import compute_kpis, main_insight


class TestKpis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        db = Path(cls.tmp.name) / "test.db"
        run_pipeline(db, Path(cls.tmp.name) / "brutes")
        cls.kpis = compute_kpis(db)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_indicateurs_globaux_coherents(self):
        global_kpi = self.kpis["global"]
        self.assertGreater(global_kpi["circulations"], 20000)
        self.assertGreater(global_kpi["voyageurs"], 1_000_000)
        self.assertLess(global_kpi["regularite_5min_pct"],
                        global_kpi["regularite_15min_pct"])
        self.assertLess(global_kpi["a_l_heure_pct"],
                        global_kpi["regularite_5min_pct"])
        self.assertLess(global_kpi["retard_median_min"],
                        global_kpi["retard_p95_min"])

    def test_six_lignes_et_six_mois(self):
        self.assertEqual(len(self.kpis["par_ligne"]), 6)
        self.assertEqual(len(self.kpis["par_mois"]), 6)

    def test_ligne_des_cimes_la_plus_fragile(self):
        self.assertEqual(self.kpis["par_ligne"][0]["line_code"], "L4")
        fragile = self.kpis["ligne_la_plus_fragile"]
        self.assertLess(
            fragile["avril_juin"]["regularite_5min_pct"],
            fragile["janvier_mars"]["regularite_5min_pct"] - 10,
        )
        self.assertGreater(
            fragile["avril_juin"]["taux_suppression_pct"],
            fragile["janvier_mars"]["taux_suppression_pct"],
        )

    def test_cause_dominante_infrastructure(self):
        top = self.kpis["par_cause"][0]
        self.assertEqual(top["cause_family"], "Infrastructure")
        total_share = sum(c["part_minutes_pct"] for c in self.kpis["par_cause"])
        self.assertAlmostEqual(total_share, 100.0, delta=0.5)

    def test_pointe_plus_fragile_que_creuse(self):
        self.assertLess(self.kpis["pointe"]["regularite_5min_pct"],
                        self.kpis["creuse"]["regularite_5min_pct"])

    def test_insight_chiffre(self):
        insight = main_insight(self.kpis)
        self.assertIn("Ligne des Cimes", insight)
        self.assertIn("%", insight)


if __name__ == "__main__":
    unittest.main()
