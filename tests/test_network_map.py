"""Tests de la carte schématique du réseau et de l'état des lignes."""

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from app.api import make_handler
from app.dashboard import render_dashboard
from app.etl import run_pipeline
from app.generator import LINES, STATIONS
from app.kpi import compute_kpis
from app.network_map import (
    LINE_PATHS,
    STATION_LAYOUT,
    build_map_state,
    interchange_stations,
    main,
    network_map_snapshot,
    render_network_map,
    status_for,
)

# Même journée de référence que le flux, les alertes et les incidents.
JOUR = "2026-06-17"


def _row(code, regularity, circulations=20, cancellations=0):
    return {
        "line_code": code,
        "line_name": f"Ligne {code}",
        "regularite_5min_pct": regularity,
        "circulations": circulations,
        "suppressions": cancellations,
        "retard_moyen_min": 5.0,
    }


class TestPlanSchematique(unittest.TestCase):
    def test_toutes_les_gares_et_les_lignes_du_referentiel(self):
        self.assertEqual(set(STATION_LAYOUT), {s.code for s in STATIONS})
        self.assertEqual(set(LINE_PATHS), {line.code for line in LINES})
        covered = {code for path in LINE_PATHS.values() for code in path}
        self.assertEqual(covered, {s.code for s in STATIONS})

    def test_extremites_conformes_au_referentiel(self):
        for line in LINES:
            path = LINE_PATHS[line.code]
            self.assertEqual(path[0], line.origin, line.code)
            self.assertEqual(path[-1], line.destination, line.code)

    def test_correspondances(self):
        self.assertEqual(interchange_stations(), {"VAL", "GAR", "UNI"})

    def test_seuils_des_alertes(self):
        self.assertEqual(status_for(60.0, 10), "fluide")
        self.assertEqual(status_for(59.9, 10), "vigilance")
        self.assertEqual(status_for(50.0, 10), "vigilance")
        self.assertEqual(status_for(49.9, 10), "critique")
        # Aucune circulation assurée : pas de 0 % trompeur.
        self.assertEqual(status_for(0.0, 0), "sans données")

    def test_ligne_absente_du_perimetre(self):
        state = build_map_state([_row("L1", 72.0)])
        by_code = {entry["ligne"]: entry for entry in state}
        self.assertEqual(len(state), 6)
        self.assertEqual(by_code["L1"]["etat"], "fluide")
        self.assertEqual(by_code["L4"]["etat"], "sans données")
        self.assertIsNone(by_code["L4"]["regularite_5min_pct"])

    def test_rendu_svg_complet(self):
        svg = render_network_map(
            [_row("L1", 72.0), _row("L4", 28.6)],
            title="Carte de test",
            subtitle="Sous-titre de test",
        )
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn("Carte de test", svg)
        for station in STATIONS:
            self.assertIn(station.name, svg)
        self.assertIn("L4 · 28,6 %", svg)
        self.assertIn("L2 · —", svg)  # ligne sans données
        self.assertIn("Critique (&lt; 50 %)", svg)
        self.assertIn("Plan schématique, réseau fictif", svg)


class TestCarteJourneeDegradee(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "test.db"
        run_pipeline(cls.db, Path(cls.tmp.name) / "brutes")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_etat_a_18h30(self):
        result = network_map_snapshot(self.db, JOUR, "18:30")
        self.assertEqual(result["evenements_recus"], 111)
        self.assertEqual(
            result["synthese"],
            {"fluides": 0, "vigilance": 3, "critiques": 3,
             "sans_donnees": 0},
        )
        by_code = {e["ligne"]: e for e in result["lignes"]}
        self.assertEqual(by_code["L4"]["etat"], "critique")
        self.assertEqual(by_code["L4"]["regularite_5min_pct"], 28.6)
        self.assertEqual(by_code["L5"]["etat"], "vigilance")  # 50,0 %
        self.assertEqual(result["ligne_la_plus_fragile"]["ligne"], "L4")
        # Gares du plan, de l'origine à la destination.
        self.assertEqual(
            [g["code"] for g in by_code["L4"]["gares"]],
            ["VAL", "GAR", "COL", "CIM"],
        )

    def test_avant_le_debut_du_service(self):
        result = network_map_snapshot(self.db, JOUR, "00:00")
        self.assertEqual(result["evenements_recus"], 0)
        self.assertEqual(result["synthese"]["sans_donnees"], 6)
        self.assertIsNone(result["ligne_la_plus_fragile"])

    def test_jour_et_heure_invalides(self):
        for day, clock in (("2026-07-01", "18:30"), (JOUR, "25:00")):
            with self.assertRaises(ValueError, msg=f"{day} {clock}"):
                network_map_snapshot(self.db, day, clock)

    def test_carte_dans_le_tableau_de_bord(self):
        page = render_dashboard(compute_kpis(self.db))
        self.assertIn("Carte du réseau, état des lignes", page)
        self.assertIn("Cimes Hautes", page)
        # Régularité du semestre de la Ligne des Cimes, en vigilance.
        self.assertIn("L4 · 56,3 %", page)
        filtered = render_dashboard(compute_kpis(self.db, month=5))
        self.assertIn("mois filtré : mai 2026", filtered)

    def test_ligne_de_commande_ecrit_le_svg(self):
        target = Path(self.tmp.name) / "carte.svg"
        code = main([
            "--jour", JOUR, "--heure", "18:30",
            "--base", str(self.db), "--sortie", str(target),
        ])
        self.assertEqual(code, 0)
        svg = target.read_text(encoding="utf-8")
        self.assertIn("état du flux simulé", svg)
        self.assertIn("L4 · 28,6 %", svg)


class TestApiCarte(unittest.TestCase):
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

    def get(self, path):
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}{path}") as response:
            return (response.status,
                    response.headers.get_content_type(),
                    response.read().decode("utf-8"))

    def test_flux_carte_json(self):
        status, content_type, body = self.get(
            f"/flux/carte?jour={JOUR}&heure=18:30")
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "application/json")
        payload = json.loads(body)
        self.assertEqual(payload["synthese"]["critiques"], 3)
        self.assertEqual(len(payload["lignes"]), 6)

    def test_carte_svg(self):
        status, content_type, body = self.get(
            f"/carte.svg?jour={JOUR}&heure=18:30")
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "image/svg+xml")
        self.assertIn("Valmont Centre", body)
        self.assertIn("L4 · 28,6 %", body)

    def test_carte_invalide_400(self):
        for path in ("/flux/carte?jour=2026-07-01",
                     "/carte.svg?jour=2026-07-01"):
            with self.assertRaises(urllib.error.HTTPError) as context:
                self.get(path)
            self.assertEqual(context.exception.code, 400, path)


if __name__ == "__main__":
    unittest.main()
