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
        cls.db = db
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

    def test_filtre_par_ligne(self):
        kpis = compute_kpis(self.db, line="L4")
        entry = next(l for l in kpis["par_ligne"] if l["line_code"] == "L4")
        self.assertEqual(kpis["global"]["circulations"], entry["circulations"])
        self.assertEqual(kpis["global"]["regularite_5min_pct"],
                         entry["regularite_5min_pct"])
        # L'évolution mensuelle garde les six mois, sur la ligne choisie.
        self.assertEqual(len(kpis["par_mois"]), 6)
        self.assertEqual(sum(m["circulations"] for m in kpis["par_mois"]),
                         kpis["global"]["circulations"])
        self.assertEqual(kpis["filtres"]["perimetre"], "L4 · Ligne des Cimes")
        self.assertLess(kpis["global"]["regularite_5min_pct"],
                        kpis["global_reseau"]["regularite_5min_pct"])

    def test_filtre_par_mois(self):
        kpis = compute_kpis(self.db, month=5)
        entry = next(m for m in kpis["par_mois"] if m["month"] == 5)
        self.assertEqual(kpis["global"]["circulations"], entry["circulations"])
        # La comparaison garde les six lignes, sur le mois choisi.
        self.assertEqual(len(kpis["par_ligne"]), 6)
        self.assertEqual(sum(l["circulations"] for l in kpis["par_ligne"]),
                         kpis["global"]["circulations"])
        self.assertEqual(kpis["filtres"]["mois_libelle"], "mai 2026")

    def test_filtres_combines(self):
        combined = compute_kpis(self.db, line="L4", month=5)
        line_only = compute_kpis(self.db, line="L4")
        month_only = compute_kpis(self.db, month=5)
        self.assertLess(combined["global"]["circulations"],
                        line_only["global"]["circulations"])
        self.assertLess(combined["global"]["circulations"],
                        month_only["global"]["circulations"])
        may = next(m for m in line_only["par_mois"] if m["month"] == 5)
        self.assertEqual(combined["global"]["circulations"],
                         may["circulations"])
        self.assertEqual(combined["global"]["regularite_5min_pct"],
                         may["regularite_5min_pct"])
        self.assertIn("mai 2026", combined["filtres"]["perimetre"])
        # Les options des filtres viennent des dimensions, pas du périmètre.
        self.assertEqual(len(combined["filtres"]["lignes_disponibles"]), 6)
        self.assertEqual(len(combined["filtres"]["mois_disponibles"]), 6)

    def test_filtre_inconnu_refuse(self):
        with self.assertRaises(ValueError):
            compute_kpis(self.db, line="L9")
        with self.assertRaises(ValueError):
            compute_kpis(self.db, month=9)

    def test_insight_du_perimetre_filtre(self):
        insight = main_insight(compute_kpis(self.db, line="L4", month=5))
        self.assertIn("L4 · Ligne des Cimes · mai 2026", insight)
        self.assertIn("en dessous du réseau entier", insight)

    def test_insight_chiffre(self):
        insight = main_insight(self.kpis)
        self.assertIn("Ligne des Cimes", insight)
        self.assertIn("%", insight)


if __name__ == "__main__":
    unittest.main()
