"""Tests du rapport hebdomadaire automatique en Markdown."""

import io
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path

from app.api import make_handler
from app.etl import run_pipeline
from app.kpi import compute_kpis
from app.weekly_report import (
    build_weekly_report,
    main,
    render_markdown,
    write_weekly_report,
)


class TestRapportHebdomadaire(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "test.db"
        run_pipeline(cls.db, Path(cls.tmp.name) / "brutes")
        cls.kpis = compute_kpis(cls.db)
        cls.report = build_weekly_report(cls.db)
        cls.markdown = render_markdown(cls.report)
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

    def get(self, path):
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}{path}") as response:
            return (response.status,
                    response.headers.get_content_type(),
                    response.read().decode("utf-8"))

    def test_derniere_semaine_complete_par_defaut(self):
        week = self.report["semaine"]
        self.assertEqual(week["semaine"], "2026-S26")
        self.assertEqual(week["debut"], "2026-06-22")
        self.assertEqual(week["fin"], "2026-06-28")
        self.assertTrue(week["semaine_complete"])
        self.assertEqual(self.report["semaine_precedente"]["semaine"],
                         "2026-S25")
        # Mêmes chiffres que la comparaison semaine à semaine.
        reference = next(
            item for item in self.kpis["par_semaine"]
            if item["semaine"] == "2026-S26"
        )
        self.assertEqual(week, reference)
        self.assertEqual(week["regularite_5min_pct"], 64.5)
        self.assertEqual(week["variation_regularite_points"], -0.1)

    def test_formats_de_semaine_acceptes_et_refuses(self):
        for spec in ("2026-S14", "S14", "s14"):
            report = build_weekly_report(self.db, spec)
            self.assertEqual(report["semaine"]["semaine"], "2026-S14")
            self.assertEqual(report["semaine"]["debut"], "2026-03-30")
        for spec in ("S99", "2025-S14", "semaine 14", "2026-14"):
            with self.assertRaises(ValueError):
                build_weekly_report(self.db, spec)

    def test_detail_par_ligne_reconcilie_avec_le_reseau(self):
        by_line = self.report["par_ligne"]
        self.assertEqual(len(by_line), 6)
        regularities = [line["regularite_5min_pct"] for line in by_line]
        self.assertEqual(regularities, sorted(regularities))
        week = self.report["semaine"]
        self.assertEqual(sum(line["circulations"] for line in by_line),
                         week["circulations"])
        self.assertEqual(sum(line["voyageurs"] for line in by_line),
                         week["voyageurs"])
        self.assertEqual(sum(line["suppressions"] for line in by_line),
                         week["suppressions"])
        # La Ligne des Cimes ferme le semestre en critique.
        cimes = by_line[0]
        self.assertEqual(cimes["line_code"], "L4")
        self.assertEqual(cimes["etat"], "critique")
        self.assertLess(cimes["regularite_5min_pct"], 50)
        self.assertGreater(cimes["retard_moyen_min"], 15)
        for line in by_line[1:]:
            self.assertEqual(line["etat"], "fluide")

    def test_causes_gares_et_pointe_coherentes(self):
        by_cause = self.report["par_cause"]
        self.assertAlmostEqual(
            sum(cause["part_minutes_pct"] for cause in by_cause),
            100.0, delta=0.5,
        )
        minutes = [cause["minutes_perdues"] for cause in by_cause]
        self.assertEqual(minutes, sorted(minutes, reverse=True))
        self.assertIn("Travaux", by_cause[0]["cause_label"])

        by_station = self.report["par_gare"]
        self.assertEqual(len(by_station), 6)
        self.assertEqual(by_station[0]["station_name"], "Cimes Hautes")
        self.assertGreater(by_station[0]["ecart_retard_moyen_min"], 5)
        self.assertEqual([station["rang"] for station in by_station],
                         [1, 2, 3, 4, 5, 6])

        week = self.report["semaine"]
        self.assertEqual(
            self.report["pointe"]["circulations"]
            + self.report["creuse"]["circulations"],
            week["circulations"],
        )
        self.assertLess(self.report["pointe"]["regularite_5min_pct"],
                        self.report["creuse"]["regularite_5min_pct"])

    def test_points_de_vigilance_chiffres(self):
        points = self.report["points_vigilance"]
        text = "\n".join(points)
        self.assertIn("L4 · Ligne des Cimes en critique", text)
        self.assertIn("Cause dominante", text)
        self.assertIn("Cimes Hautes", text)
        self.assertIn("Suppressions en hausse", text)
        # Chiffres au format français, pas de point décimal.
        self.assertIn("41,3 %", text)
        self.assertNotIn("41.3", text)

    def test_markdown_complet_et_lisible(self):
        markdown = self.markdown
        for section in (
            "# Rapport hebdomadaire — 2026-S26",
            "## Synthèse",
            "## Indicateurs du réseau",
            "## Détail par ligne",
            "## Causes de retard",
            "## Gares de destination",
            "## Pointe contre creuse",
            "## Points de vigilance",
            "## Prévisions pour la semaine suivante",
            "## Méthode",
        ):
            self.assertIn(section, markdown)
        self.assertIn("entièrement simulées", markdown)
        self.assertIn("**64,5 %**", markdown)
        self.assertIn("275 742 voyageurs", markdown)
        self.assertIn("| L4 · Ligne des Cimes | critique | 41,3 |",
                      markdown)
        self.assertNotIn("None", markdown)
        # Prévisions de la semaine suivant les données, L4 en tête.
        forecast = self.report["previsions"]
        self.assertEqual(forecast["horizon"]["debut"], "2026-07-01")
        self.assertEqual(
            forecast["cellules_a_risque"][0]["line_code"], "L4")
        self.assertIn("21,3 min prévues", markdown)

    def test_semaine_passee_sans_previsions(self):
        report = build_weekly_report(self.db, "2026-S14")
        self.assertIsNone(report["previsions"])
        markdown = render_markdown(report)
        self.assertNotIn("Prévisions pour la semaine suivante", markdown)
        self.assertIn("30 mars 2026 au 5 avril 2026", markdown)
        # La chute de la L4 en S14 se lit dans le détail par ligne.
        cimes = next(line for line in report["par_ligne"]
                     if line["line_code"] == "L4")
        self.assertLess(cimes["variation_regularite_points"], -10)

    def test_semaine_partielle_signalee_sans_variation(self):
        report = build_weekly_report(self.db, "2026-S27")
        self.assertFalse(report["semaine"]["semaine_complete"])
        self.assertIsNone(report["semaine_precedente"])
        self.assertIsNone(report["previsions"])
        markdown = render_markdown(report)
        self.assertIn("semaine partielle, 2 jours", markdown)
        self.assertIn("aucune variation n'est calculée", markdown)

    def test_ecriture_du_rapport_deterministe(self):
        folder = Path(self.tmp.name) / "rapports"
        path = write_weekly_report(self.db, output_dir=folder)
        self.assertEqual(path.name, "rapport-hebdomadaire-2026-S26.md")
        content = path.read_text(encoding="utf-8")
        self.assertEqual(content, self.markdown)
        # Réécrire la même semaine donne exactement le même document.
        again = write_weekly_report(self.db, "S26", output_dir=folder)
        self.assertEqual(again.read_text(encoding="utf-8"), content)
        custom = write_weekly_report(
            self.db, "2026-S14",
            output=Path(self.tmp.name) / "s14.md",
        )
        self.assertIn("2026-S14", custom.read_text(encoding="utf-8"))

    def test_ligne_de_commande(self):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--base", str(self.db), "--afficher",
                         "--semaine", "S26"])
        self.assertEqual(code, 0)
        self.assertIn("# Rapport hebdomadaire — 2026-S26",
                      output.getvalue())

        folder = Path(self.tmp.name) / "cli"
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--base", str(self.db), "--dossier", str(folder)])
        self.assertEqual(code, 0)
        self.assertIn("Rapport hebdomadaire 2026-S26 écrit dans",
                      output.getvalue())
        self.assertTrue(
            (folder / "rapport-hebdomadaire-2026-S26.md").is_file())

    def test_endpoint_api_markdown(self):
        status, content_type, body = self.get("/rapport/hebdomadaire")
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "text/markdown")
        self.assertIn("# Rapport hebdomadaire — 2026-S26", body)

        status, _content_type, body = self.get(
            "/rapport/hebdomadaire?semaine=2026-S14")
        self.assertEqual(status, 200)
        self.assertIn("# Rapport hebdomadaire — 2026-S14", body)

        with self.assertRaises(urllib.error.HTTPError) as raised:
            self.get("/rapport/hebdomadaire?semaine=S99")
        self.assertEqual(raised.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
