"""Pipeline ETL : du fichier brut d'exploitation au modèle en étoile.

Trois étapes explicites :
1. extraction des CSV bruts,
2. nettoyage et contrôles qualité, avec un rapport de rejets motivé
   (doublons, cause hors référentiel, retard aberrant, fréquentation
   manquante, ligne inconnue),
3. chargement dans le modèle en étoile SQLite (la même structure est
   fournie en PostgreSQL dans sql/schema_postgresql.sql).
"""

from __future__ import annotations

import csv
import sqlite3
from collections import Counter
from datetime import date
from pathlib import Path

from app.generator import CAUSES, LINES, STATIONS, write_raw_csvs

KNOWN_LINES = {line.code for line in LINES}
KNOWN_CAUSES = {code for code, _l, _f, _w in CAUSES}
MAX_PLAUSIBLE_DELAY = 240  # au-delà, c'est une erreur de saisie, pas un retard

SCHEMA_SQLITE = """
CREATE TABLE dim_date (
    date_key TEXT PRIMARY KEY,
    year INTEGER NOT NULL,
    month INTEGER NOT NULL,
    month_label TEXT NOT NULL,
    weekday INTEGER NOT NULL,
    is_weekend INTEGER NOT NULL
);
CREATE TABLE dim_line (
    line_code TEXT PRIMARY KEY,
    line_name TEXT NOT NULL,
    origin_name TEXT NOT NULL,
    destination_name TEXT NOT NULL
);
CREATE TABLE dim_station (
    station_code TEXT PRIMARY KEY,
    station_name TEXT NOT NULL,
    zone TEXT NOT NULL
);
CREATE TABLE dim_cause (
    cause_code TEXT PRIMARY KEY,
    cause_label TEXT NOT NULL,
    cause_family TEXT NOT NULL
);
CREATE TABLE fact_circulation (
    circulation_id TEXT PRIMARY KEY,
    date_key TEXT NOT NULL REFERENCES dim_date(date_key),
    line_code TEXT NOT NULL REFERENCES dim_line(line_code),
    origin_code TEXT NOT NULL REFERENCES dim_station(station_code),
    destination_code TEXT NOT NULL REFERENCES dim_station(station_code),
    cause_code TEXT REFERENCES dim_cause(cause_code),
    planned_departure TEXT NOT NULL,
    planned_arrival TEXT NOT NULL,
    actual_arrival TEXT,
    delay_minutes INTEGER,
    cancelled INTEGER NOT NULL,
    passengers INTEGER NOT NULL,
    is_peak INTEGER NOT NULL
);
CREATE INDEX idx_fact_date ON fact_circulation(date_key);
CREATE INDEX idx_fact_line ON fact_circulation(line_code);
"""

MONTH_LABELS = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]


def clean_rows(raw_rows: list[dict]) -> tuple[list[dict], Counter]:
    """Nettoie les circulations brutes et motive chaque rejet."""
    clean: list[dict] = []
    rejects: Counter = Counter()
    seen_ids: set[str] = set()

    for row in raw_rows:
        circulation_id = row["circulation_id"]
        if circulation_id in seen_ids:
            rejects["doublon"] += 1
            continue
        seen_ids.add(circulation_id)

        if row["line_code"] not in KNOWN_LINES:
            rejects["ligne inconnue"] += 1
            continue
        if row["cause_code"] and row["cause_code"] not in KNOWN_CAUSES:
            rejects["cause hors référentiel"] += 1
            continue
        if row["passengers"] == "" or row["passengers"] is None:
            rejects["fréquentation manquante"] += 1
            continue

        cancelled = int(row["cancelled"])
        delay = None
        if not cancelled:
            try:
                delay = int(row["delay_minutes"])
            except (TypeError, ValueError):
                rejects["retard illisible"] += 1
                continue
            if delay < 0 or delay > MAX_PLAUSIBLE_DELAY:
                rejects["retard aberrant"] += 1
                continue

        clean.append(
            {
                "circulation_id": circulation_id,
                "date_key": row["date"],
                "line_code": row["line_code"],
                "origin_code": row["origin_code"],
                "destination_code": row["destination_code"],
                "cause_code": row["cause_code"] or None,
                "planned_departure": row["planned_departure"],
                "planned_arrival": row["planned_arrival"],
                "actual_arrival": row["actual_arrival"] or None,
                "delay_minutes": delay,
                "cancelled": cancelled,
                "passengers": int(row["passengers"]),
                "is_peak": int(row["peak"]),
            }
        )
    return clean, rejects


def _date_dimension(rows: list[dict]) -> list[tuple]:
    days = sorted({row["date_key"] for row in rows})
    dimension = []
    for iso in days:
        day = date.fromisoformat(iso)
        dimension.append(
            (
                iso,
                day.year,
                day.month,
                f"{MONTH_LABELS[day.month - 1]} {day.year}",
                day.weekday(),
                1 if day.weekday() >= 5 else 0,
            )
        )
    return dimension


def load_warehouse(db_path: str | Path, raw_directory: str | Path) -> dict:
    """Charge le modèle en étoile et retourne le bilan du pipeline."""
    raw_path = Path(raw_directory) / "circulations_brutes.csv"
    with raw_path.open(encoding="utf-8") as handle:
        raw_rows = list(csv.DictReader(handle))

    clean, rejects = clean_rows(raw_rows)

    connection = sqlite3.connect(db_path)
    try:
        connection.executescript("DROP TABLE IF EXISTS fact_circulation;"
                                 "DROP TABLE IF EXISTS dim_date;"
                                 "DROP TABLE IF EXISTS dim_line;"
                                 "DROP TABLE IF EXISTS dim_station;"
                                 "DROP TABLE IF EXISTS dim_cause;")
        connection.executescript(SCHEMA_SQLITE)
        names = {s.code: s.name for s in STATIONS}
        connection.executemany(
            "INSERT INTO dim_line VALUES (?, ?, ?, ?)",
            [
                (line.code, line.name, names[line.origin], names[line.destination])
                for line in LINES
            ],
        )
        connection.executemany(
            "INSERT INTO dim_station VALUES (?, ?, ?)",
            [(s.code, s.name, s.zone) for s in STATIONS],
        )
        connection.executemany(
            "INSERT INTO dim_cause VALUES (?, ?, ?)",
            [(code, label, family) for code, label, family, _w in CAUSES],
        )
        connection.executemany(
            "INSERT INTO dim_date VALUES (?, ?, ?, ?, ?, ?)", _date_dimension(clean)
        )
        connection.executemany(
            "INSERT INTO fact_circulation VALUES "
            "(:circulation_id, :date_key, :line_code, :origin_code, "
            ":destination_code, :cause_code, :planned_departure, "
            ":planned_arrival, :actual_arrival, :delay_minutes, :cancelled, "
            ":passengers, :is_peak)",
            clean,
        )
        connection.commit()
    finally:
        connection.close()

    return {
        "lignes_brutes": len(raw_rows),
        "lignes_chargees": len(clean),
        "rejets": dict(rejects),
        "total_rejets": sum(rejects.values()),
    }


def run_pipeline(db_path: str | Path = "donnees/pilotage_transport.db",
                 raw_directory: str | Path = "donnees/brutes") -> dict:
    """Génère le brut puis charge l'entrepôt, en une commande."""
    write_raw_csvs(raw_directory)
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    return load_warehouse(db_path, raw_directory)


if __name__ == "__main__":
    report = run_pipeline()
    print(f"Lignes brutes : {report['lignes_brutes']}")
    print(f"Lignes chargées : {report['lignes_chargees']}")
    print(f"Rejets qualité : {report['total_rejets']} {report['rejets']}")
