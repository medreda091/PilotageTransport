"""Chargement du modèle en étoile dans PostgreSQL.

Le pipeline charge d'abord SQLite (démonstration locale, aucun service
à installer), puis ce module recopie le même modèle en étoile dans
PostgreSQL quand DATABASE_URL est définie : c'est la base que Power BI
interroge via les requêtes Power Query du dossier powerbi/.

Le chargement est idempotent : schéma et vues sont créés si besoin,
les tables sont vidées puis rechargées dans une seule transaction.
Un échec en cours de route annule tout, la base garde son état précédent.
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

SQL_DIRECTORY = Path(__file__).resolve().parent.parent / "sql"

# Ordre de chargement : les dimensions avant les faits (clés étrangères).
# Le troisième élément liste les colonnes booléennes, stockées en 0/1
# dans SQLite et en vrai booléen dans PostgreSQL.
TABLES = [
    ("dim_date",
     ["date_key", "year", "month", "month_label", "weekday", "is_weekend"],
     {"is_weekend"}),
    ("dim_line",
     ["line_code", "line_name", "origin_name", "destination_name"],
     set()),
    ("dim_station",
     ["station_code", "station_name", "zone"],
     set()),
    ("dim_cause",
     ["cause_code", "cause_label", "cause_family"],
     set()),
    ("fact_circulation",
     ["circulation_id", "date_key", "line_code", "origin_code",
      "destination_code", "cause_code", "planned_departure",
      "planned_arrival", "actual_arrival", "delay_minutes", "cancelled",
      "passengers", "is_peak"],
     {"cancelled", "is_peak"}),
]


def read_warehouse(db_path: str | Path) -> dict[str, list[tuple]]:
    """Lit le modèle en étoile SQLite, booléens convertis pour PostgreSQL."""
    connection = sqlite3.connect(db_path)
    try:
        warehouse = {}
        for table, columns, boolean_columns in TABLES:
            rows = connection.execute(
                f"SELECT {', '.join(columns)} FROM {table} ORDER BY {columns[0]}"
            ).fetchall()
            warehouse[table] = [
                tuple(
                    bool(value) if column in boolean_columns else value
                    for column, value in zip(columns, row)
                )
                for row in rows
            ]
        return warehouse
    finally:
        connection.close()


def _connect(database_url: str):
    # Import paresseux : la démonstration SQLite et les tests n'ont pas
    # besoin du pilote PostgreSQL, seule la stack Docker l'installe.
    import psycopg

    return psycopg.connect(database_url)


def load_postgres(db_path: str | Path, database_url: str,
                  connect=None, attempts: int = 10,
                  retry_delay: float = 2.0) -> dict[str, int]:
    """Recopie le modèle en étoile dans PostgreSQL, retourne les volumes.

    La connexion est retentée quelques fois : dans Docker Compose,
    PostgreSQL peut accepter les connexions un peu après son healthcheck.
    """
    warehouse = read_warehouse(db_path)
    if not warehouse["fact_circulation"]:
        raise ValueError("aucune circulation à charger : lancer le pipeline d'abord")

    connect = connect or _connect
    last_error: Exception | None = None
    connection = None
    for attempt in range(attempts):
        try:
            connection = connect(database_url)
            break
        except Exception as error:  # base pas encore prête, on retente
            last_error = error
            if attempt + 1 < attempts:
                time.sleep(retry_delay)
    if connection is None:
        raise ConnectionError(
            f"PostgreSQL injoignable après {attempts} tentatives"
        ) from last_error

    try:
        with connection.cursor() as cursor:
            for filename in ("schema_postgresql.sql", "vues_analytiques.sql"):
                cursor.execute((SQL_DIRECTORY / filename).read_text(encoding="utf-8"))
            tables = ", ".join(table for table, _c, _b in TABLES)
            cursor.execute(f"TRUNCATE {tables}")
            for table, columns, _booleans in TABLES:
                placeholders = ", ".join(["%s"] * len(columns))
                cursor.executemany(
                    f"INSERT INTO {table} ({', '.join(columns)}) "
                    f"VALUES ({placeholders})",
                    warehouse[table],
                )
            counts = {}
            for table, _columns, _booleans in TABLES:
                cursor.execute(f"SELECT COUNT(*) FROM {table}")
                counts[table] = cursor.fetchone()[0]
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

    expected = {table: len(rows) for table, rows in warehouse.items()}
    if counts != expected:
        raise RuntimeError(f"volumes PostgreSQL incohérents : {counts} != {expected}")
    return counts


if __name__ == "__main__":
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL non définie : rien à charger dans PostgreSQL")
    result = load_postgres(os.environ.get("PILOTAGE_DB", "donnees/pilotage_transport.db"), url)
    print("PostgreSQL chargé : " + ", ".join(
        f"{table} {count} lignes" for table, count in result.items()))
