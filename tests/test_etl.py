"""Tests du pipeline ETL et de ses contrôles qualité."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.etl import clean_rows, run_pipeline


def raw_row(**overrides):
    row = {
        "circulation_id": "CIRC-000001",
        "date": "2026-03-02",
        "line_code": "L1",
        "origin_code": "VAL",
        "destination_code": "POR",
        "planned_departure": "2026-03-02T08:00",
        "planned_arrival": "2026-03-02T09:00",
        "actual_arrival": "2026-03-02T09:03",
        "delay_minutes": 3,
        "cancelled": 0,
        "cause_code": "",
        "passengers": 300,
        "peak": 1,
    }
    row.update(overrides)
    return row


class TestCleanRows(unittest.TestCase):
    def test_ligne_saine_conservee(self):
        clean, rejects = clean_rows([raw_row()])
        self.assertEqual(len(clean), 1)
        self.assertEqual(sum(rejects.values()), 0)

    def test_doublon_rejete(self):
        clean, rejects = clean_rows([raw_row(), raw_row()])
        self.assertEqual(len(clean), 1)
        self.assertEqual(rejects["doublon"], 1)

    def test_cause_hors_referentiel_rejetee(self):
        clean, rejects = clean_rows([raw_row(cause_code="INCONNUE_X", delay_minutes=20)])
        self.assertEqual(len(clean), 0)
        self.assertEqual(rejects["cause hors référentiel"], 1)

    def test_retard_negatif_aberrant_rejete(self):
        clean, rejects = clean_rows([raw_row(delay_minutes=-45)])
        self.assertEqual(len(clean), 0)
        self.assertEqual(rejects["retard aberrant"], 1)

    def test_frequentation_manquante_rejetee(self):
        clean, rejects = clean_rows([raw_row(passengers="")])
        self.assertEqual(len(clean), 0)
        self.assertEqual(rejects["fréquentation manquante"], 1)

    def test_supprimee_sans_retard_acceptee(self):
        clean, _rejects = clean_rows(
            [raw_row(cancelled=1, delay_minutes="", actual_arrival="",
                     passengers=0, cause_code="METEO")]
        )
        self.assertEqual(len(clean), 1)
        self.assertIsNone(clean[0]["delay_minutes"])


class TestPipelineComplet(unittest.TestCase):
    def test_chargement_modele_etoile(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.db"
            report = run_pipeline(db, Path(tmp) / "brutes")
            self.assertGreater(report["lignes_chargees"], 20000)
            self.assertGreater(report["total_rejets"], 0)
            self.assertEqual(
                report["lignes_brutes"],
                report["lignes_chargees"] + report["total_rejets"],
            )
            connection = sqlite3.connect(db)
            try:
                facts = connection.execute(
                    "SELECT COUNT(*) FROM fact_circulation").fetchone()[0]
                lines = connection.execute(
                    "SELECT COUNT(*) FROM dim_line").fetchone()[0]
                orphans = connection.execute(
                    "SELECT COUNT(*) FROM fact_circulation f "
                    "LEFT JOIN dim_line l ON l.line_code = f.line_code "
                    "WHERE l.line_code IS NULL").fetchone()[0]
            finally:
                connection.close()
            self.assertEqual(facts, report["lignes_chargees"])
            self.assertEqual(lines, 6)
            self.assertEqual(orphans, 0)


if __name__ == "__main__":
    unittest.main()
