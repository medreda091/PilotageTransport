"""Tests de la comparaison semaine à semaine."""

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
from app.weekly import format_comparison, main, weekly_comparison


class TestComparaisonHebdomadaire(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "test.db"
        run_pipeline(cls.db, Path(cls.tmp.name) / "brutes")
        cls.kpis = compute_kpis(cls.db)
        cls.weeks = cls.kpis["par_semaine"]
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

    def test_vingt_sept_semaines_iso_dont_vingt_cinq_completes(self):
        self.assertEqual(len(self.weeks), 27)
        self.assertEqual(self.weeks[0]["semaine"], "2026-S01")
        self.assertEqual(self.weeks[-1]["semaine"], "2026-S27")
        complete = [w for w in self.weeks if w["semaine_complete"]]
        self.assertEqual(len(complete), 25)
        # Semaines ISO du lundi au dimanche, enchaînées sans trou.
        for previous, current in zip(self.weeks, self.weeks[1:]):
            self.assertLess(previous["debut"], current["debut"])
            self.assertEqual(current["semaine_iso"],
                             previous["semaine_iso"] + 1)

    def test_semaines_partielles_signalees_sans_variation(self):
        first, last = self.weeks[0], self.weeks[-1]
        self.assertEqual(first["jours_presents"], 4)
        self.assertEqual(last["jours_presents"], 2)
        for week in (first, last):
            self.assertFalse(week["semaine_complete"])
            self.assertIsNone(week["variation_regularite_points"])
            self.assertEqual(week["tendance"], "semaine partielle")
        # La première semaine complète n'a pas de précédente complète.
        self.assertIsNone(self.weeks[1]["variation_regularite_points"])
        self.assertEqual(self.weeks[1]["tendance"],
                         "sans semaine complète précédente")

    def test_volumes_reconcilies_avec_le_global(self):
        global_kpi = self.kpis["global"]
        self.assertEqual(sum(w["circulations"] for w in self.weeks),
                         global_kpi["circulations"])
        self.assertEqual(sum(w["voyageurs"] for w in self.weeks),
                         global_kpi["voyageurs"])
        self.assertEqual(sum(w["suppressions"] for w in self.weeks),
                         global_kpi["suppressions"])

    def test_variations_coherentes_avec_la_semaine_precedente(self):
        for previous, current in zip(self.weeks, self.weeks[1:]):
            if current["variation_regularite_points"] is None:
                continue
            self.assertTrue(current["semaine_complete"])
            self.assertTrue(previous["semaine_complete"])
            self.assertAlmostEqual(
                current["variation_regularite_points"],
                current["regularite_5min_pct"]
                - previous["regularite_5min_pct"],
                delta=0.11,
            )
            delta = current["variation_regularite_points"]
            expected = (
                "amélioration" if delta >= 1
                else "dégradation" if delta <= -1
                else "stable"
            )
            self.assertEqual(current["tendance"], expected)

    def test_synthese_reseau(self):
        summary = weekly_comparison(self.db)["synthese"]
        self.assertEqual(summary["semaines"], 27)
        self.assertEqual(summary["semaines_completes"], 25)
        self.assertEqual(
            summary["derniere_semaine_complete"]["semaine"], "2026-S26")
        self.assertEqual(
            summary["semaine_precedente_complete"]["semaine"], "2026-S25")
        self.assertEqual(summary["meilleure_semaine"]["semaine"], "2026-S03")
        self.assertEqual(summary["pire_semaine"]["semaine"], "2026-S19")
        self.assertEqual(
            summary["plus_forte_baisse"]["semaine"], "2026-S19")
        self.assertLess(
            summary["plus_forte_baisse"]["variation_regularite_points"], -5)
        self.assertGreater(
            summary["plus_forte_hausse"]["variation_regularite_points"], 5)

    def test_ligne_des_cimes_chute_fin_mars(self):
        # Le décrochage de la L4 se voit à la semaine près : chute en
        # S14 (30 mars), là où la moyenne mensuelle le dilue.
        comparison = weekly_comparison(self.db, line="L4")
        summary = comparison["synthese"]
        self.assertEqual(summary["plus_forte_baisse"]["semaine"], "2026-S14")
        self.assertLess(
            summary["plus_forte_baisse"]["variation_regularite_points"], -10)
        self.assertEqual(summary["pire_semaine"]["semaine"], "2026-S26")
        self.assertLess(summary["pire_semaine"]["regularite_5min_pct"], 45)
        weeks = compute_kpis(self.db, line="L4")["par_semaine"]
        self.assertEqual(
            sum(w["circulations"] for w in weeks),
            compute_kpis(self.db, line="L4")["global"]["circulations"],
        )

    def test_filtre_mois_ne_tronque_pas_les_semaines(self):
        weeks = compute_kpis(self.db, month=5)["par_semaine"]
        self.assertEqual(len(weeks), 27)
        self.assertEqual(weeks, self.weeks)

    def test_dernieres_semaines_et_valeurs_invalides(self):
        comparison = weekly_comparison(self.db, last=4)
        self.assertEqual(len(comparison["semaines_affichees"]), 4)
        self.assertEqual(
            comparison["semaines_affichees"][-1]["semaine"], "2026-S27")
        # La synthèse porte toujours sur tout le semestre.
        self.assertEqual(comparison["synthese"]["semaines"], 27)
        with self.assertRaises(ValueError):
            weekly_comparison(self.db, last=0)
        with self.assertRaises(ValueError):
            weekly_comparison(self.db, line="L9")

    def test_texte_et_ligne_de_commande(self):
        text = format_comparison(weekly_comparison(self.db, last=4))
        self.assertIn("27 semaines ISO, 25 complètes", text)
        self.assertIn("2026-S26", text)
        self.assertIn("(partielle, 2 jours)", text)
        self.assertIn("Lecture : dernière semaine complète 2026-S26", text)
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--base", str(self.db), "--ligne", "L4",
                         "--dernieres", "2"])
        self.assertEqual(code, 0)
        self.assertIn("L4 · Ligne des Cimes", output.getvalue())
        self.assertNotIn("2026-S24 du", output.getvalue())

    def test_api_kpi_semaines(self):
        status, payload = self.get_json("/kpi/semaines")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload), 27)
        self.assertEqual(payload[0]["semaine"], "2026-S01")
        self.assertIsNone(payload[0]["variation_regularite_points"])
        status, payload = self.get_json("/kpi/semaines?ligne=L4")
        self.assertEqual(status, 200)
        drop = min(
            (w for w in payload
             if w["variation_regularite_points"] is not None),
            key=lambda w: w["variation_regularite_points"],
        )
        self.assertEqual(drop["semaine"], "2026-S14")
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.get_json("/kpi/semaines?ligne=L9")
        self.assertEqual(context.exception.code, 400)

    def test_dashboard_affiche_la_comparaison(self):
        page = render_dashboard(self.kpis)
        self.assertIn("Comparaison semaine à semaine", page)
        self.assertIn("Dernière semaine complète 2026-S26", page)
        self.assertIn("2026-S27 (partielle)", page)
        self.assertIn("/kpi/semaines", page)
        line_page = render_dashboard(compute_kpis(self.db, line="L4"))
        self.assertIn("Plus forte baisse", line_page)
        self.assertIn("2026-S14", line_page)


if __name__ == "__main__":
    unittest.main()
