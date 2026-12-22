"""Point d'entrée : pipeline complet puis service du tableau de bord."""

from __future__ import annotations

import os

from app.api import serve
from app.etl import run_pipeline

DB_PATH = os.environ.get("PILOTAGE_DB", "donnees/pilotage_transport.db")
PORT = int(os.environ.get("PORT", "8000"))


def main() -> None:
    report = run_pipeline(DB_PATH)
    print(
        f"Pipeline : {report['lignes_chargees']} circulations chargées, "
        f"{report['total_rejets']} rejets qualité {report['rejets']}"
    )
    serve(DB_PATH, port=PORT)


if __name__ == "__main__":
    main()
