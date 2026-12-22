"""API REST légère, bibliothèque standard uniquement.

Endpoints :
- GET /health               état du service
- GET /kpi                  indicateurs globaux et insight principal
- GET /kpi/lignes           régularité par ligne
- GET /kpi/mois             évolution mensuelle
- GET /kpi/causes           causes de retard et minutes perdues
- GET /circulations?ligne=L4&retard_min=15&limite=50
                            circulations filtrées, plus en retard d'abord
- GET /                    tableau de bord HTML
"""

from __future__ import annotations

import json
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from app.dashboard import render_dashboard
from app.kpi import compute_kpis, main_insight


def list_circulations(db_path: str | Path, line: str | None = None,
                      min_delay: int = 0, limit: int = 50) -> list[dict]:
    limit = max(1, min(limit, 500))
    query = (
        "SELECT circulation_id, date_key, line_code, planned_departure, "
        "planned_arrival, actual_arrival, delay_minutes, cancelled, "
        "passengers, cause_code FROM fact_circulation "
        "WHERE COALESCE(delay_minutes, 0) >= ?"
    )
    params: list = [min_delay]
    if line:
        query += " AND line_code = ?"
        params.append(line)
    query += " ORDER BY COALESCE(delay_minutes, 0) DESC, planned_departure LIMIT ?"
    params.append(limit)

    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in connection.execute(query, params)]
    finally:
        connection.close()


def make_handler(db_path: str | Path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):  # journal silencieux, propre en démo
            pass

        def _send(self, payload, status=200, content_type="application/json"):
            body = (
                payload.encode("utf-8")
                if isinstance(payload, str)
                else json.dumps(payload, ensure_ascii=False).encode("utf-8")
            )
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802 - signature imposée par http.server
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)
            kpis = None

            def get_kpis():
                nonlocal kpis
                if kpis is None:
                    kpis = compute_kpis(db_path)
                return kpis

            if parsed.path == "/health":
                self._send({"statut": "ok", "service": "PilotageTransport"})
            elif parsed.path == "/":
                self._send(render_dashboard(get_kpis()), content_type="text/html")
            elif parsed.path == "/kpi":
                data = get_kpis()
                self._send(
                    {
                        "global": data["global"],
                        "pointe": data["pointe"],
                        "creuse": data["creuse"],
                        "insight": main_insight(data),
                    }
                )
            elif parsed.path == "/kpi/lignes":
                self._send(get_kpis()["par_ligne"])
            elif parsed.path == "/kpi/mois":
                self._send(get_kpis()["par_mois"])
            elif parsed.path == "/kpi/causes":
                self._send(get_kpis()["par_cause"])
            elif parsed.path == "/circulations":
                line = params.get("ligne", [None])[0]
                try:
                    min_delay = int(params.get("retard_min", ["0"])[0])
                    limit = int(params.get("limite", ["50"])[0])
                except ValueError:
                    self._send({"erreur": "retard_min et limite doivent être des entiers"},
                               status=400)
                    return
                self._send(list_circulations(db_path, line, min_delay, limit))
            else:
                self._send({"erreur": "route inconnue"}, status=404)

    return Handler


def serve(db_path: str | Path = "donnees/pilotage_transport.db",
          host: str = "0.0.0.0", port: int = 8000) -> None:
    server = ThreadingHTTPServer((host, port), make_handler(db_path))
    print(f"PilotageTransport sur http://{host}:{port} (Ctrl+C pour arrêter)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
