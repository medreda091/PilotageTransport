"""Tests de l'export CSV du modèle en étoile pour Power BI."""

import csv
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.etl import SCHEMA_SQLITE
from app.export_csv import export_csv
from app.postgres_loader import TABLES


def build_warehouse(path: Path) -> Path:
    connection = sqlite3.connect(path)
    connection.executescript(SCHEMA_SQLITE)
    connection.executemany(
        "INSERT INTO dim_date VALUES (?, ?, ?, ?, ?, ?)",
        [("2026-03-02", 2026, 3, "mars 2026", 0, 0),
         ("2026-03-01", 2026, 3, "mars 2026", 6, 1)],
    )
    connection.executemany(
        "INSERT INTO dim_line VALUES (?, ?, ?, ?)",
        [("L1", "Ligne du Val", "Valbrune", "Portclair")],
    )
    connection.executemany(
        "INSERT INTO dim_station VALUES (?, ?, ?)",
        [("VAL", "Valbrune", "centre"), ("POR", "Portclair", "littoral")],
    )
    connection.executemany(
        "INSERT INTO dim_cause VALUES (?, ?, ?)",
        [("METEO", "Météo défavorable", "externe")],
    )
    connection.executemany(
        "INSERT INTO fact_circulation VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("CIRC-2", "2026-03-02", "L1", "VAL", "POR", "METEO",
             "2026-03-02T10:00", "2026-03-02T11:00", None,
             None, 1, 0, 0),
            ("CIRC-1", "2026-03-02", "L1", "VAL", "POR", None,
             "2026-03-02T08:00", "2026-03-02T09:00", "2026-03-02T09:03",
             3, 0, 300, 1),
            ("CIRC-3", "2026-03-01", "L1", "POR", "VAL", "METEO",
             "2026-03-01T08:00", "2026-03-01T09:00", "2026-03-01T09:20",
             20, 0, 150, 0),
        ],
    )
    connection.commit()
    connection.close()
    return path


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


class ExportCsvTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.db_path = build_warehouse(root / "entrepot.db")
        self.output = root / "export"

    def test_exporte_les_cinq_tables_et_le_manifeste(self):
        counts = export_csv(self.db_path, self.output)
        self.assertEqual(
            counts,
            {"dim_date": 2, "dim_line": 1, "dim_station": 2,
             "dim_cause": 1, "fact_circulation": 3},
        )
        for table, columns, _booleans in TABLES:
            rows = read_csv(self.output / f"{table}.csv")
            self.assertEqual(len(rows), counts[table], table)
            self.assertEqual(list(rows[0].keys()), columns, table)
        manifest = json.loads(
            (self.output / "manifeste.json").read_text(encoding="utf-8")
        )
        for table, _columns, _booleans in TABLES:
            entry = manifest["tables"][table]
            self.assertEqual(entry["lignes"], counts[table], table)
            self.assertEqual(
                entry["sha256"],
                hashlib.sha256(
                    (self.output / entry["fichier"]).read_bytes()
                ).hexdigest(),
                table,
            )

    def test_tri_cellules_vides_et_accents(self):
        export_csv(self.db_path, self.output)
        facts = read_csv(self.output / "fact_circulation.csv")
        # Tri par clé : l'ordre d'insertion ne ressort pas dans l'export.
        self.assertEqual(
            [row["circulation_id"] for row in facts],
            ["CIRC-1", "CIRC-2", "CIRC-3"],
        )
        cancelled = facts[1]
        self.assertEqual(cancelled["cancelled"], "1")
        self.assertEqual(cancelled["delay_minutes"], "")
        self.assertEqual(cancelled["actual_arrival"], "")
        self.assertEqual(facts[0]["cause_code"], "")
        causes = read_csv(self.output / "dim_cause.csv")
        self.assertEqual(causes[0]["cause_label"], "Météo défavorable")
        dates = read_csv(self.output / "dim_date.csv")
        self.assertEqual(dates[0]["date_key"], "2026-03-01")
        self.assertEqual(dates[0]["is_weekend"], "1")

    def test_volumes_reconcilies_avec_les_kpi(self):
        export_csv(self.db_path, self.output)
        facts = read_csv(self.output / "fact_circulation.csv")
        connection = sqlite3.connect(self.db_path)
        try:
            passengers, cancelled = connection.execute(
                "SELECT SUM(passengers), SUM(cancelled) FROM fact_circulation"
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(
            sum(int(row["passengers"]) for row in facts), passengers
        )
        self.assertEqual(
            sum(int(row["cancelled"]) for row in facts), cancelled
        )
        # Régularité 5 min recalculée depuis le CSV, comme la mesure DAX.
        assured = [row for row in facts if row["cancelled"] == "0"]
        on_time = [row for row in assured if int(row["delay_minutes"]) < 5]
        self.assertEqual((len(on_time), len(assured)), (1, 2))

    def test_reexport_identique_a_loctet_pres(self):
        export_csv(self.db_path, self.output)
        first = {path.name: path.read_bytes()
                 for path in sorted(self.output.iterdir())}
        export_csv(self.db_path, self.output)
        second = {path.name: path.read_bytes()
                  for path in sorted(self.output.iterdir())}
        self.assertEqual(first, second)

    def test_base_absente_refusee_sans_creer_de_fichier(self):
        missing = Path(self.temporary.name) / "absente.db"
        with self.assertRaises(FileNotFoundError):
            export_csv(missing, self.output)
        self.assertFalse(missing.exists())
        self.assertFalse(self.output.exists())

    def test_faits_vides_refuses(self):
        empty = Path(self.temporary.name) / "vide.db"
        connection = sqlite3.connect(empty)
        connection.executescript(SCHEMA_SQLITE)
        connection.commit()
        connection.close()
        with self.assertRaises(ValueError):
            export_csv(empty, self.output)
        self.assertFalse(self.output.exists())

    def test_cle_etrangere_orpheline_refusee(self):
        connection = sqlite3.connect(self.db_path)
        connection.execute(
            "INSERT INTO fact_circulation VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("CIRC-9", "2026-03-02", "L9", "VAL", "POR", None,
             "2026-03-02T12:00", "2026-03-02T13:00", "2026-03-02T13:01",
             1, 0, 10, 0),
        )
        connection.commit()
        connection.close()
        with self.assertRaises(ValueError):
            export_csv(self.db_path, self.output)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
