"""API REST légère, bibliothèque standard uniquement.

Endpoints :
- GET /health               état du service (jamais mis en cache)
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
- GET /circulations?ligne=L4&retard_min=15&page=2&par_page=50
                            circulations filtrées, plus en retard
                            d'abord, paginées : la réponse porte les
                            données et les métadonnées de pagination
                            (page, par_page, total, pages, précédente,
                            suivante). ``limite`` reste accepté comme
                            alias de ``par_page``.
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
inconnue, un paramètre inconnu ou un paramètre hors bornes renvoie un
400 motivé ; seule la méthode GET est acceptée (405 sinon).

Cache : les réponses GET réussies (hors ``/health``) portent un ETag
fort et ``Cache-Control: public, max-age=60`` ; un ``If-None-Match``
qui correspond renvoie 304 sans corps. Le serveur garde aussi les
réponses 60 secondes en mémoire (en-tête ``X-Cache: MISS`` puis
``HIT``), invalidées dès que le fichier de base change, pour ne pas
recalculer les indicateurs à chaque appel.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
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

MAX_PER_PAGE = 200
CACHE_TTL_SECONDS = 60
CACHE_MAX_ENTRIES = 128

# Paramètres acceptés par route : tout autre paramètre est un 400
# motivé plutôt qu'un filtre silencieusement ignoré.
ALLOWED_PARAMS = {
    "/health": set(),
    "/": {"ligne", "mois"},
    "/kpi": {"ligne", "mois"},
    "/kpi/lignes": {"ligne", "mois"},
    "/kpi/mois": {"ligne", "mois"},
    "/kpi/semaines": {"ligne", "mois"},
    "/kpi/causes": {"ligne", "mois"},
    "/kpi/gares": {"ligne", "mois"},
    "/kpi/previsions": {"ligne", "horizon"},
    "/rapport/hebdomadaire": {"semaine"},
    "/circulations": {"ligne", "retard_min", "limite", "page", "par_page"},
    "/flux": {"jour", "heure"},
    "/flux/evenements": {"jour", "heure", "limite"},
    "/flux/alertes": {"jour", "heure"},
    "/flux/incidents": {"jour", "heure"},
    "/flux/carte": {"jour", "heure"},
    "/carte.svg": {"jour", "heure"},
}


def _circulations_where(line: str | None, min_delay: int):
    query = "WHERE COALESCE(delay_minutes, 0) >= ?"
    params: list = [min_delay]
    if line:
        query += " AND line_code = ?"
        params.append(line)
    return query, params


def list_circulations(db_path: str | Path, line: str | None = None,
                      min_delay: int = 0, limit: int = 50,
                      offset: int = 0) -> list[dict]:
    """Circulations filtrées, plus en retard d'abord, ordre stable.

    L'identifiant départage les retards égaux : deux pages successives
    ne se recouvrent jamais et leur union suit toujours le même ordre.
    """
    limit = max(1, min(limit, MAX_PER_PAGE))
    offset = max(0, offset)
    where, params = _circulations_where(line, min_delay)
    query = (
        "SELECT circulation_id, date_key, line_code, planned_departure, "
        "planned_arrival, actual_arrival, delay_minutes, cancelled, "
        f"passengers, cause_code FROM fact_circulation {where} "
        "ORDER BY COALESCE(delay_minutes, 0) DESC, planned_departure, "
        "circulation_id LIMIT ? OFFSET ?"
    )
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in
                connection.execute(query, [*params, limit, offset])]
    finally:
        connection.close()


def paginate_circulations(db_path: str | Path, line: str | None = None,
                          min_delay: int = 0, page: int = 1,
                          per_page: int = 50) -> dict:
    """Une page de circulations et ses métadonnées de pagination.

    Lève ValueError, avec le motif, si la page, la taille de page, le
    retard minimal ou la ligne sont hors bornes : l'appelant HTTP en
    fait un 400, jamais une page silencieusement tronquée.
    """
    if page < 1:
        raise ValueError("page doit être un entier supérieur ou égal à 1")
    if not 1 <= per_page <= MAX_PER_PAGE:
        raise ValueError(
            f"par_page doit être entre 1 et {MAX_PER_PAGE}"
        )
    if min_delay < 0:
        raise ValueError("retard_min doit être supérieur ou égal à 0")
    connection = sqlite3.connect(db_path)
    try:
        if line:
            known = [row[0] for row in connection.execute(
                "SELECT line_code FROM dim_line ORDER BY line_code"
            )]
            if line not in known:
                raise ValueError(
                    f"ligne inconnue : {line} "
                    f"(attendu {' à '.join([known[0], known[-1]])})"
                )
        where, params = _circulations_where(line, min_delay)
        total = connection.execute(
            f"SELECT COUNT(*) FROM fact_circulation {where}", params
        ).fetchone()[0]
    finally:
        connection.close()
    pages = (total + per_page - 1) // per_page if total else 0
    rows = list_circulations(db_path, line, min_delay, per_page,
                             offset=(page - 1) * per_page)
    return {
        "donnees": rows,
        "pagination": {
            "page": page,
            "par_page": per_page,
            "total": total,
            "pages": pages,
            "a_precedente": page > 1 and total > 0,
            "a_suivante": page < pages,
        },
    }


def make_handler(db_path: str | Path,
                 cache_ttl_seconds: int = CACHE_TTL_SECONDS):
    # Cache mémoire partagé par toutes les requêtes du serveur :
    # clé (route, paramètres triés, empreinte du fichier de base),
    # valeur (expiration, corps, type de contenu, ETag). L'empreinte
    # du fichier invalide tout dès que le pipeline réécrit la base.
    cache: dict = {}
    cache_lock = threading.Lock()

    def db_stamp():
        try:
            stat = Path(db_path).stat()
        except OSError:
            return (0, 0)
        return (stat.st_mtime_ns, stat.st_size)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):  # journal silencieux, propre en démo
            pass

        def _send_bytes(self, body, status=200,
                        content_type="application/json", etag=None,
                        cache_control="no-store", cache_status=None,
                        extra_headers=None):
            if etag and status == 200:
                wanted = self.headers.get("If-None-Match", "")
                candidates = [part.strip() for part in wanted.split(",")]
                if etag in candidates or "*" in candidates:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", cache_control)
                    if cache_status:
                        self.send_header("X-Cache", cache_status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            if etag:
                self.send_header("ETag", etag)
            if cache_status:
                self.send_header("X-Cache", cache_status)
            for name, value in (extra_headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _send(self, payload, status=200, content_type="application/json",
                  cacheable=False, cache_key=None, extra_headers=None):
            body = (
                payload.encode("utf-8")
                if isinstance(payload, str)
                else json.dumps(payload, ensure_ascii=False).encode("utf-8")
            )
            if cacheable and status == 200:
                etag = '"' + hashlib.sha256(body).hexdigest() + '"'
                if cache_key is not None:
                    with cache_lock:
                        now = time.monotonic()
                        for key in [k for k, v in cache.items()
                                    if v[0] <= now]:
                            del cache[key]
                        while len(cache) >= CACHE_MAX_ENTRIES:
                            cache.pop(next(iter(cache)))
                        cache[cache_key] = (
                            now + cache_ttl_seconds, body, content_type, etag,
                        )
                self._send_bytes(
                    body, status, content_type, etag=etag,
                    cache_control=f"public, max-age={cache_ttl_seconds}",
                    cache_status="MISS" if cache_key is not None else None,
                    extra_headers=extra_headers,
                )
            else:
                self._send_bytes(body, status, content_type,
                                 extra_headers=extra_headers)

        def _method_not_allowed(self):
            self._send(
                {"erreur": "méthode non autorisée, utiliser GET"},
                status=405, extra_headers={"Allow": "GET"},
            )

        do_POST = _method_not_allowed  # noqa: N815 - imposé par http.server
        do_PUT = _method_not_allowed  # noqa: N815
        do_PATCH = _method_not_allowed  # noqa: N815
        do_DELETE = _method_not_allowed  # noqa: N815

        def do_GET(self):  # noqa: N802 - signature imposée par http.server
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)

            if parsed.path not in ALLOWED_PARAMS:
                self._send({"erreur": "route inconnue"}, status=404)
                return
            unknown = sorted(set(params) - ALLOWED_PARAMS[parsed.path])
            if unknown:
                self._send(
                    {"erreur": "paramètre inconnu : " + ", ".join(unknown)},
                    status=400,
                )
                return

            # /health reste toujours frais : il prouve que le service
            # répond maintenant, pas il y a une minute.
            cache_key = None
            if parsed.path != "/health":
                cache_key = (
                    parsed.path,
                    tuple(sorted((name, tuple(values))
                                 for name, values in params.items())),
                    db_stamp(),
                )
                with cache_lock:
                    entry = cache.get(cache_key)
                    if entry and entry[0] <= time.monotonic():
                        del cache[cache_key]
                        entry = None
                if entry:
                    _, body, content_type, etag = entry
                    self._send_bytes(
                        body, 200, content_type, etag=etag,
                        cache_control=f"public, max-age={cache_ttl_seconds}",
                        cache_status="HIT",
                    )
                    return

            def send(payload, status=200, content_type="application/json"):
                self._send(payload, status=status, content_type=content_type,
                           cacheable=True, cache_key=cache_key)

            def send_error(message, status=400):
                self._send({"erreur": message}, status=status)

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
                    send(build(get_kpis()))
                except ValueError as error:
                    send_error(str(error))

            def int_param(name, default):
                raw = params.get(name, [None])[0]
                if raw is None:
                    return default
                try:
                    return int(raw)
                except ValueError:
                    raise ValueError(
                        f"{name} doit être un entier"
                    ) from None

            if parsed.path == "/health":
                self._send({"statut": "ok", "service": "PilotageTransport"})
            elif parsed.path == "/":
                try:
                    page = render_dashboard(get_kpis())
                except ValueError as error:
                    send_error(str(error))
                else:
                    send(page, content_type="text/html")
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
                    horizon = int_param("horizon", 7)
                except ValueError as error:
                    send_error(str(error))
                    return
                try:
                    send(delay_forecast(db_path, line=line,
                                        horizon_days=horizon))
                except ValueError as error:
                    send_error(str(error))
            elif parsed.path == "/rapport/hebdomadaire":
                week_spec = params.get("semaine", [None])[0] or None
                try:
                    report = build_weekly_report(db_path, week_spec)
                except ValueError as error:
                    send_error(str(error))
                else:
                    send(render_markdown(report),
                         content_type="text/markdown")
            elif parsed.path == "/circulations":
                line = params.get("ligne", [""])[0].strip().upper() or None
                try:
                    min_delay = int_param("retard_min", 0)
                    page = int_param("page", 1)
                    per_page = int_param("par_page", None)
                    legacy_limit = int_param("limite", None)
                    if per_page is not None and legacy_limit is not None \
                            and per_page != legacy_limit:
                        raise ValueError(
                            "par_page et limite se contredisent, "
                            "n'en donner qu'un"
                        )
                    if per_page is None:
                        per_page = legacy_limit if legacy_limit is not None \
                            else 50
                    send(paginate_circulations(
                        db_path, line=line, min_delay=min_delay,
                        page=page, per_page=per_page,
                    ))
                except ValueError as error:
                    send_error(str(error))
            elif parsed.path in ("/flux", "/flux/evenements", "/flux/alertes",
                                 "/flux/incidents", "/flux/carte",
                                 "/carte.svg"):
                day = params.get("jour", [None])[0] or None
                clock = params.get("heure", [DEFAULT_CLOCK])[0] or DEFAULT_CLOCK
                try:
                    if parsed.path == "/flux":
                        send(snapshot(db_path, day, clock))
                    elif parsed.path == "/flux/alertes":
                        send(alerts_snapshot(db_path, day, clock))
                    elif parsed.path == "/flux/incidents":
                        send(incidents_snapshot(db_path, day, clock))
                    elif parsed.path == "/flux/carte":
                        send(network_map_snapshot(db_path, day, clock))
                    elif parsed.path == "/carte.svg":
                        send(live_map_svg(db_path, day, clock),
                             content_type="image/svg+xml")
                    else:
                        send(received_events(
                            db_path, day, clock, int_param("limite", 50),
                        ))
                except ValueError as error:
                    send_error(str(error))

    return Handler


def serve(db_path: str | Path = "donnees/pilotage_transport.db",
          host: str = "0.0.0.0", port: int = 8000) -> None:
    server = ThreadingHTTPServer((host, port), make_handler(db_path))
    print(f"PilotageTransport sur http://{host}:{port} (Ctrl+C pour arrêter)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
