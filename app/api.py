"""API REST légère, bibliothèque standard uniquement.

Endpoints :
- GET /health               état du service
- GET /kpi?ligne=L4&mois=5  indicateurs du périmètre et insight
- GET /kpi/lignes?mois=5    régularité par ligne (toutes les lignes)
- GET /kpi/mois?ligne=L4    évolution mensuelle (tous les mois)
- GET /kpi/semaines?ligne=L4
                            comparaison semaine à semaine (semaines
                            ISO, variations contre la semaine
                            précédente, partielles signalées)
- GET /kpi/causes?ligne=L4&mois=5
                            causes de retard du périmètre
- GET /kpi/gares?ligne=L4&mois=5
                            classement des gares de destination par
                            retard moyen décroissant, sur le périmètre
- GET /kpi/previsions?ligne=L4&horizon=7
                            prévisions du retard moyen par ligne et
                            tranche horaire sur les jours suivant les
                            données (niveau récent 28 jours × indice de
                            tranche × indice du jour, rétro-test inclus)
- GET /rapport/hebdomadaire?semaine=2026-S26
                            rapport hebdomadaire en Markdown (synthèse,
                            indicateurs contre la semaine précédente,
                            lignes, causes, gares, points de vigilance) ;
                            sans paramètre, dernière semaine complète
- GET /circulations?ligne=L4&retard_min=15&limite=50
                            circulations filtrées, plus en retard d'abord
- GET /flux?jour=2026-06-17&heure=18:30
                            état du réseau après rejeu minute par minute
                            du flux simulé de la journée, à l'heure dite
- GET /flux/evenements?jour=2026-06-17&heure=18:30&limite=20
                            derniers événements reçus à l'heure simulée
- GET /flux/alertes?jour=2026-06-17&heure=18:30
                            alertes de seuil sur la régularité horaire
                            (vigilance sous 60 %, critique sous 50 %,
                            fenêtre glissante de trois heures)
- GET /flux/incidents?jour=2026-06-17&heure=18:30
                            journal des incidents : épisodes dégradés
                            par ligne (suppressions et arrivées à
                            15 minutes et plus, regroupés à 60 minutes
                            d'écart au plus), gravité et statut
- GET /flux/carte?jour=2026-06-17&heure=18:30
                            état des six lignes du plan schématique
                            (fluide, vigilance, critique, sans données)
- GET /carte.svg?jour=2026-06-17&heure=18:30
                            carte du réseau en SVG, coloriée par état
                            des lignes à l'heure simulée
- GET /?ligne=L4&mois=5    tableau de bord HTML, filtrable par ligne/mois

``ligne`` est un code de ligne (L1 à L6), ``mois`` un numéro de mois
présent dans les données (1 à 6) ; les deux sont facultatifs et se
combinent. ``jour`` (AAAA-MM-JJ) et ``heure`` (HH:MM) pilotent le flux
simulé ; sans eux, dernière journée des données à 18 h 30. Une valeur
inconnue renvoie un 400 motivé.
"""

from __future__ import annotations

import json
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from app.alerts import alerts_snapshot
from app.dashboard import render_dashboard
from app.forecast import delay_forecast
from app.incidents import incidents_snapshot
from app.kpi import compute_kpis, main_insight
from app.network_map import live_map_svg, network_map_snapshot
from app.realtime import DEFAULT_CLOCK, received_events, snapshot
from app.weekly_report import build_weekly_report, render_markdown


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

            def parse_filters():
                """(ligne, mois) depuis la query, ou lève ValueError."""
                line = params.get("ligne", [""])[0].strip().upper() or None
                raw_month = params.get("mois", [""])[0].strip()
                if not raw_month:
                    return line, None
                try:
                    return line, int(raw_month)
                except ValueError:
                    raise ValueError(
                        "mois doit être un entier (ex. mois=5 pour mai)"
                    ) from None

            def get_kpis():
                nonlocal kpis
                if kpis is None:
                    line, month = parse_filters()
                    kpis = compute_kpis(db_path, line=line, month=month)
                return kpis

            def send_kpis(build):
                try:
                    self._send(build(get_kpis()))
                except ValueError as error:
                    self._send({"erreur": str(error)}, status=400)

            if parsed.path == "/health":
                self._send({"statut": "ok", "service": "PilotageTransport"})
            elif parsed.path == "/":
                try:
                    page = render_dashboard(get_kpis())
                except ValueError as error:
                    self._send({"erreur": str(error)}, status=400)
                else:
                    self._send(page, content_type="text/html")
            elif parsed.path == "/kpi":
                send_kpis(lambda data: {
                    "global": data["global"],
                    "pointe": data["pointe"],
                    "creuse": data["creuse"],
                    "filtres": data["filtres"],
                    "insight": main_insight(data),
                })
            elif parsed.path == "/kpi/lignes":
                send_kpis(lambda data: data["par_ligne"])
            elif parsed.path == "/kpi/mois":
                send_kpis(lambda data: data["par_mois"])
            elif parsed.path == "/kpi/semaines":
                send_kpis(lambda data: data["par_semaine"])
            elif parsed.path == "/kpi/causes":
                send_kpis(lambda data: data["par_cause"])
            elif parsed.path == "/kpi/gares":
                send_kpis(lambda data: data["par_gare"])
            elif parsed.path == "/kpi/previsions":
                line = params.get("ligne", [""])[0].strip().upper() or None
                try:
                    horizon = int(params.get("horizon", ["7"])[0])
                except ValueError:
                    self._send(
                        {"erreur": "horizon doit être un entier de jours"},
                        status=400,
                    )
                    return
                try:
                    self._send(delay_forecast(db_path, line=line,
                                              horizon_days=horizon))
                except ValueError as error:
                    self._send({"erreur": str(error)}, status=400)
            elif parsed.path == "/rapport/hebdomadaire":
                week_spec = params.get("semaine", [None])[0] or None
                try:
                    report = build_weekly_report(db_path, week_spec)
                except ValueError as error:
                    self._send({"erreur": str(error)}, status=400)
                else:
                    self._send(render_markdown(report),
                               content_type="text/markdown")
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
            elif parsed.path in ("/flux", "/flux/evenements", "/flux/alertes",
                                 "/flux/incidents", "/flux/carte",
                                 "/carte.svg"):
                day = params.get("jour", [None])[0] or None
                clock = params.get("heure", [DEFAULT_CLOCK])[0] or DEFAULT_CLOCK
                try:
                    if parsed.path == "/flux":
                        self._send(snapshot(db_path, day, clock))
                    elif parsed.path == "/flux/alertes":
                        self._send(alerts_snapshot(db_path, day, clock))
                    elif parsed.path == "/flux/incidents":
                        self._send(incidents_snapshot(db_path, day, clock))
                    elif parsed.path == "/flux/carte":
                        self._send(network_map_snapshot(db_path, day, clock))
                    elif parsed.path == "/carte.svg":
                        self._send(live_map_svg(db_path, day, clock),
                                   content_type="image/svg+xml")
                    else:
                        try:
                            limit = int(params.get("limite", ["50"])[0])
                        except ValueError:
                            raise ValueError(
                                "limite doit être un entier"
                            ) from None
                        self._send(received_events(db_path, day, clock, limit))
                except ValueError as error:
                    self._send({"erreur": str(error)}, status=400)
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
