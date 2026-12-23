"""Export CSV du modèle en étoile, prêt à importer dans Power BI.

Alternative au chargement PostgreSQL : sans Docker ni base à installer,
les cinq tables du modèle en étoile sont écrites en CSV (un fichier par
table, mêmes colonnes et mêmes définitions que l'API, les vues SQL et
les mesures DAX). Dans Power BI Desktop, « Obtenir les données » →
« Texte/CSV » suffit, puis on recrée les relations décrites dans
powerbi/modele_etoile.md.

L'export est déterministe (tri par clé, aucun horodatage) : relancé sur
la même base, il produit des fichiers identiques à l'octet près. Un
manifeste JSON accompagne les CSV avec le volume de chaque table et
l'empreinte SHA-256 de chaque fichier, pour vérifier qu'un import porte
bien sur l'export attendu. Les valeurs absentes (retard et cause d'une
circulation supprimée) deviennent des cellules vides, et les indicateurs
0/1 restent numériques pour coller aux mesures DAX.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sqlite3
import tempfile
from pathlib import Path

from app.postgres_loader import TABLES

DEFAULT_DB = "donnees/pilotage_transport.db"
DEFAULT_OUTPUT = "donnees/export"
MANIFEST_NAME = "manifeste.json"


def _read_table(connection: sqlite3.Connection, table: str,
                columns: list[str]) -> list[tuple]:
    try:
        return connection.execute(
            f"SELECT {', '.join(columns)} FROM {table} ORDER BY {columns[0]}"
        ).fetchall()
    except sqlite3.Error as error:
        raise ValueError(
            f"table {table} illisible ({error}) : "
            "lancer d'abord le pipeline avec python3 -m app.etl"
        ) from error


def _check_warehouse(connection: sqlite3.Connection,
                     warehouse: dict[str, list[tuple]]) -> None:
    if not warehouse["fact_circulation"]:
        raise ValueError(
            "aucune circulation à exporter : "
            "lancer d'abord le pipeline avec python3 -m app.etl"
        )
    violations = connection.execute("PRAGMA foreign_key_check").fetchall()
    if violations:
        tables = sorted({row[0] for row in violations})
        raise ValueError(
            "clés étrangères orphelines dans "
            + ", ".join(tables)
            + " : export refusé, relancer le pipeline"
        )


def _write_csv(path: Path, columns: list[str], rows: list[tuple]) -> None:
    # utf-8-sig : Power BI et Excel lisent les accents sans réglage.
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(
            ["" if value is None else value for value in row] for row in rows
        )


def _verify_csv(path: Path, columns: list[str], expected_rows: int) -> None:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        count = sum(1 for _row in reader)
    if header != columns or count != expected_rows:
        raise RuntimeError(
            f"export incohérent pour {path.name} : "
            f"en-tête {header}, {count} lignes au lieu de {expected_rows}"
        )


def export_csv(db_path: str | Path = DEFAULT_DB,
               output_directory: str | Path = DEFAULT_OUTPUT) -> dict:
    """Écrit les cinq tables en CSV plus le manifeste, retourne les volumes."""
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(
            f"base introuvable ({db_path}) : "
            "lancer d'abord le pipeline avec python3 -m app.etl"
        )
    output = Path(output_directory)

    connection = sqlite3.connect(db_path)
    try:
        warehouse = {
            table: _read_table(connection, table, columns)
            for table, columns, _booleans in TABLES
        }
        _check_warehouse(connection, warehouse)
    finally:
        connection.close()

    output.parent.mkdir(parents=True, exist_ok=True)
    manifest: dict = {
        "description": (
            "Export CSV du modèle en étoile PilotageTransport "
            "(données simulées du réseau fictif Horizon), "
            "prêt à importer dans Power BI Desktop."
        ),
        "tables": {},
    }
    # Écriture dans un dossier temporaire puis déplacement : un échec en
    # cours d'export ne laisse jamais un jeu de CSV à moitié à jour.
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        staging = Path(temporary)
        for table, columns, _booleans in TABLES:
            rows = warehouse[table]
            filename = f"{table}.csv"
            _write_csv(staging / filename, columns, rows)
            _verify_csv(staging / filename, columns, len(rows))
            manifest["tables"][table] = {
                "fichier": filename,
                "lignes": len(rows),
                "colonnes": columns,
                "sha256": hashlib.sha256(
                    (staging / filename).read_bytes()
                ).hexdigest(),
            }
        (staging / MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        output.mkdir(parents=True, exist_ok=True)
        for filename in [f"{table}.csv" for table, _c, _b in TABLES]:
            shutil.move(staging / filename, output / filename)
        shutil.move(staging / MANIFEST_NAME, output / MANIFEST_NAME)

    return {table: len(rows) for table, rows in warehouse.items()}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Exporte le modèle en étoile en CSV pour Power BI."
    )
    parser.add_argument("--base", default=DEFAULT_DB,
                        help="base SQLite du modèle en étoile")
    parser.add_argument("--sortie", default=DEFAULT_OUTPUT,
                        help="dossier de destination des CSV")
    arguments = parser.parse_args()
    counts = export_csv(arguments.base, arguments.sortie)
    print(
        "Export CSV terminé dans "
        + arguments.sortie
        + " : "
        + ", ".join(f"{table} {count} lignes"
                    for table, count in counts.items())
    )


if __name__ == "__main__":
    main()
