"""Tests du chargement PostgreSQL, avec une fausse connexion.

La vraie base est vérifiée par la CI Docker (comptage des faits et des
vues après démarrage de la stack) ; ici on couvre la logique : ordre de
chargement, conversion des booléens, idempotence, transaction, reprises.
"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.etl import SCHEMA_SQLITE
from app.postgres_loader import load_postgres, read_warehouse


def build_warehouse(path: Path) -> Path:
    connection = sqlite3.connect(path)
    connection.executescript(SCHEMA_SQLITE)
    connection.executemany(
        "INSERT INTO dim_date VALUES (?, ?, ?, ?, ?, ?)",
        [("2026-03-02", 2026, 3, "mars 2026", 0, 0)],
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
            ("CIRC-1", "2026-03-02", "L1", "VAL", "POR", None,
             "2026-03-02T08:00", "2026-03-02T09:00", "2026-03-02T09:03",
             3, 0, 300, 1),
            ("CIRC-2", "2026-03-02", "L1", "VAL", "POR", "METEO",
             "2026-03-02T10:00", "2026-03-02T11:00", None,
             None, 1, 0, 0),
        ],
    )
    connection.commit()
    connection.close()
    return path


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self._count_table = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query):
        self.connection.statements.append(query)
        if query.startswith("SELECT COUNT(*) FROM "):
            self._count_table = query.rsplit(" ", 1)[-1]

    def executemany(self, query, rows):
        if self.connection.fail_on_insert:
            raise RuntimeError("panne simulée pendant l'insertion")
        table = query.split("INSERT INTO ")[1].split(" ")[0]
        self.connection.inserted[table] = list(rows)
        self.connection.insert_order.append(table)

    def fetchone(self):
        return (len(self.connection.inserted[self._count_table]),)


class FakeConnection:
    def __init__(self, fail_on_insert=False):
        self.statements = []
        self.inserted = {}
        self.insert_order = []
        self.fail_on_insert = fail_on_insert
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


class TestChargementPostgres(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = build_warehouse(Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_booleens_convertis_pour_postgresql(self):
        warehouse = read_warehouse(self.db)
        facts = warehouse["fact_circulation"]
        self.assertEqual(facts[0][10], False)   # cancelled
        self.assertEqual(facts[0][12], True)    # is_peak
        self.assertEqual(facts[1][10], True)    # circulation supprimée
        self.assertIsNone(facts[1][9])          # pas de retard mesuré
        self.assertEqual(warehouse["dim_date"][0][5], False)

    def test_dimensions_chargees_avant_les_faits(self):
        fake = FakeConnection()
        counts = load_postgres(self.db, "postgresql://exemple",
                               connect=lambda _url: fake)
        self.assertEqual(
            fake.insert_order,
            ["dim_date", "dim_line", "dim_station", "dim_cause",
             "fact_circulation"],
        )
        self.assertEqual(counts["fact_circulation"], 2)
        self.assertEqual(counts["dim_station"], 2)
        # Schéma et vues créés, tables vidées avant rechargement.
        joined = "\n".join(fake.statements)
        self.assertIn("CREATE TABLE IF NOT EXISTS fact_circulation", joined)
        self.assertIn("vue_regularite_lignes", joined)
        self.assertIn("TRUNCATE dim_date", joined)
        self.assertTrue(fake.committed)
        self.assertTrue(fake.closed)

    def test_echec_annule_la_transaction(self):
        fake = FakeConnection(fail_on_insert=True)
        with self.assertRaises(RuntimeError):
            load_postgres(self.db, "postgresql://exemple",
                          connect=lambda _url: fake)
        self.assertTrue(fake.rolled_back)
        self.assertFalse(fake.committed)
        self.assertTrue(fake.closed)

    def test_connexion_retentee_si_base_pas_prete(self):
        fake = FakeConnection()
        calls = []

        def flaky_connect(_url):
            calls.append(1)
            if len(calls) < 3:
                raise ConnectionError("base pas encore prête")
            return fake

        counts = load_postgres(self.db, "postgresql://exemple",
                               connect=flaky_connect, retry_delay=0)
        self.assertEqual(len(calls), 3)
        self.assertEqual(counts["fact_circulation"], 2)

    def test_entrepot_vide_refuse_avant_connexion(self):
        empty = Path(self.tmp.name) / "vide.db"
        connection = sqlite3.connect(empty)
        connection.executescript(SCHEMA_SQLITE)
        connection.close()
        with self.assertRaises(ValueError):
            load_postgres(empty, "postgresql://exemple",
                          connect=lambda _url: self.fail("ne doit pas se connecter"))


if __name__ == "__main__":
    unittest.main()
