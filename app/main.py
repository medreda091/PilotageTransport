"""Point d'entrée : pipeline complet puis service du tableau de bord.

Si DATABASE_URL est définie (stack Docker Compose), le modèle en étoile
est aussi chargé dans PostgreSQL pour l'import Power BI.
"""

from __future__ import annotations

import os

from app.api import serve
from app.etl import run_pipeline
from app.postgres_loader import load_postgres

DB_PATH = os.environ.get("PILOTAGE_DB", "donnees/pilotage_transport.db")
PORT = int(os.environ.get("PORT", "8000"))


def main() -> None:
    report = run_pipeline(DB_PATH)
    print(
        f"Pipeline : {report['lignes_chargees']} circulations chargées, "
        f"{report['total_rejets']} rejets qualité {report['rejets']}"
    )
    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        counts = load_postgres(DB_PATH, database_url)
        print(
            "PostgreSQL chargé : "
            + ", ".join(f"{table} {count} lignes"
                        for table, count in counts.items())
        )
    serve(DB_PATH, port=PORT)


if __name__ == "__main__":
    main()
