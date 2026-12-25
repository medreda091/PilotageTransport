"""Flux temps réel simulé : rejeu minute par minute d'une journée.

Le modèle en étoile contient l'historique complet ; ce module le relit
comme un flux d'exploitation : les circulations d'une journée sont
rejouées dans l'ordre chronologique, minute simulée par minute simulée,
et ingérées une à une dans un état courant. À tout instant simulé, on
peut donc répondre à la question du poste de régulation : « où en est le
réseau maintenant ? » — régularité depuis le début du service,
suppressions annoncées, arrivées très en retard, détail par ligne et
derniers événements reçus.

Convention d'événement, comme dans un vrai flux :
- une circulation assurée produit un événement « arrivee » à son heure
  d'arrivée réelle ;
- une circulation supprimée produit un événement « suppression » à son
  heure de départ prévue (c'est là que la suppression est annoncée).

Les indicateurs de l'état courant utilisent exactement les définitions
de app.kpi (régularité à 5 minutes sur les circulations assurées, taux
de suppression sur les circulations connues à l'instant simulé). Les
données restent celles de la démonstration : réseau fictif, journées
simulées.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, datetime, time, timedelta
from pathlib import Path

from app.kpi import _regularity

# Heure simulée par défaut : la pointe du soir, le moment où le poste de
# régulation a le plus besoin de l'état du réseau.
DEFAULT_CLOCK = "18:30"
VERY_LATE_MINUTES = 15


def parse_clock(day: str, clock: str) -> datetime:
    """Convertit (jour ISO, heure HH:MM) en instant simulé, ou lève ValueError."""
    try:
        parsed_day = date.fromisoformat(day)
    except (TypeError, ValueError):
        raise ValueError(
            f"jour invalide : {day} (format attendu AAAA-MM-JJ, ex. 2026-06-17)"
        ) from None
    try:
        parsed_time = time.fromisoformat(clock)
    except (TypeError, ValueError):
        raise ValueError(
            f"heure invalide : {clock} (format attendu HH:MM, ex. 18:30)"
        ) from None
    if parsed_time.second or parsed_time.microsecond:
        raise ValueError(
            f"heure invalide : {clock} (précision à la minute, ex. 18:30)"
        )
    return datetime.combine(parsed_day, parsed_time)


def _available_days(connection: sqlite3.Connection) -> tuple[str, str]:
    row = connection.execute(
        "SELECT MIN(date_key), MAX(date_key) FROM fact_circulation"
    ).fetchone()
    if row is None or row[0] is None:
        raise ValueError("aucune circulation chargée : lancer d'abord le pipeline")
    return row[0], row[1]


def load_day_events(
    db_path: str | Path, day: str | None = None
) -> tuple[str, list[dict]]:
    """Événements d'une journée, triés dans l'ordre d'ingestion du flux.

    Sans jour précisé, on rejoue la dernière journée des données.
    """
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        first_day, last_day = _available_days(connection)
        day = day or last_day
        # Valide le format avant de comparer aux journées disponibles.
        parse_clock(day, "00:00")
        if day < first_day or day > last_day:
            raise ValueError(
                f"jour inconnu : {day} "
                f"(journées disponibles : {first_day} à {last_day})"
            )
        rows = connection.execute(
            "SELECT f.circulation_id, f.line_code, l.line_name, "
            "f.planned_departure, f.planned_arrival, f.actual_arrival, "
            "f.delay_minutes, f.cancelled, f.passengers, "
            "o.station_name AS origin_name, "
            "d.station_name AS destination_name, c.cause_label "
            "FROM fact_circulation f "
            "JOIN dim_line l ON l.line_code = f.line_code "
            "JOIN dim_station o ON o.station_code = f.origin_code "
            "JOIN dim_station d ON d.station_code = f.destination_code "
            "LEFT JOIN dim_cause c ON c.cause_code = f.cause_code "
            "WHERE f.date_key = ?",
            (day,),
        ).fetchall()
    finally:
        connection.close()

    if not rows:
        raise ValueError(f"aucune circulation le {day}")

    events = []
    for row in rows:
        cancelled = bool(row["cancelled"])
        event_time = row["planned_departure"] if cancelled else row["actual_arrival"]
        events.append(
            {
                "heure_evenement": event_time,
                "type": "suppression" if cancelled else "arrivee",
                "circulation_id": row["circulation_id"],
                "ligne": row["line_code"],
                "ligne_libelle": row["line_name"],
                "origine": row["origin_name"],
                "destination": row["destination_name"],
                "depart_prevu": row["planned_departure"],
                "arrivee_prevue": row["planned_arrival"],
                "arrivee_reelle": row["actual_arrival"],
                "retard_min": row["delay_minutes"],
                "cause": row["cause_label"],
                "voyageurs": row["passengers"],
            }
        )
    # Ordre d'ingestion : chronologique, identifiant en départage pour
    # que le rejeu soit strictement déterministe.
    events.sort(key=lambda event: (event["heure_evenement"],
                                   event["circulation_id"]))
    return day, events


class LiveState:
    """État courant du réseau, alimenté événement par événement."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def ingest(self, event: dict) -> None:
        self.events.append(event)

    def _rows(self, events: list[dict]) -> list[tuple]:
        return [
            (event["retard_min"], 1 if event["type"] == "suppression" else 0,
             event["voyageurs"])
            for event in events
        ]

    def summary(self) -> dict:
        by_line = []
        for code in sorted({event["ligne"] for event in self.events}):
            line_events = [e for e in self.events if e["ligne"] == code]
            by_line.append(
                {
                    "line_code": code,
                    "line_name": line_events[0]["ligne_libelle"],
                    **_regularity(self._rows(line_events)),
                }
            )
        by_line.sort(key=lambda item: item["regularite_5min_pct"])
        return {
            "global": _regularity(self._rows(self.events)),
            "arrivees_tres_en_retard": sum(
                1
                for event in self.events
                if event["type"] == "arrivee"
                and (event["retard_min"] or 0) >= VERY_LATE_MINUTES
            ),
            "par_ligne": by_line,
        }


def replay_until(events: list[dict], day: str, clock: str) -> LiveState:
    """Rejoue le flux minute par minute, de minuit à l'heure simulée.

    L'ingestion avance minute par minute comme le ferait le flux réel ;
    seuls les événements dont l'heure est atteinte entrent dans l'état.
    """
    deadline = parse_clock(day, clock)
    state = LiveState()
    pending = list(events)
    minute = datetime.combine(date.fromisoformat(day), time())
    while minute <= deadline:
        stamp = minute.isoformat(timespec="minutes")
        while pending and pending[0]["heure_evenement"] <= stamp:
            state.ingest(pending.pop(0))
        minute += timedelta(minutes=1)
    return state


def snapshot(
    db_path: str | Path,
    day: str | None = None,
    clock: str = DEFAULT_CLOCK,
    last_events: int = 10,
) -> dict:
    """État du réseau à l'heure simulée, après rejeu du flux du jour."""
    day, events = load_day_events(db_path, day)
    state = replay_until(events, day, clock)
    received = state.events
    return {
        "jour": day,
        "heure_simulee": clock,
        "evenements_recus": len(received),
        "circulations_prevues_jour": len(events),
        "circulations_restantes": len(events) - len(received),
        **state.summary(),
        "derniers_evenements": received[-last_events:] if last_events else [],
    }


def received_events(
    db_path: str | Path,
    day: str | None = None,
    clock: str = DEFAULT_CLOCK,
    limit: int = 50,
) -> list[dict]:
    """Derniers événements reçus à l'heure simulée, plus récents d'abord."""
    limit = max(1, min(limit, 500))
    day, events = load_day_events(db_path, day)
    state = replay_until(events, day, clock)
    return list(reversed(state.events[-limit:]))


def hourly_checkpoints(
    db_path: str | Path, day: str | None = None
) -> list[dict]:
    """État du réseau à chaque heure pleine, de 6 h à 23 h.

    Sert au rejeu en ligne de commande : on voit la régularité de la
    journée se construire heure après heure.
    """
    day, events = load_day_events(db_path, day)
    checkpoints = []
    for hour in range(6, 24):
        clock = f"{hour:02d}:00"
        state = replay_until(events, day, clock)
        checkpoints.append(
            {
                "heure_simulee": clock,
                "evenements_recus": len(state.events),
                **state.summary(),
            }
        )
    return checkpoints


def _fr(value: float, digits: int = 1) -> str:
    """Nombre au format français (virgule décimale) pour la console."""
    return f"{value:.{digits}f}".replace(".", ",")


def _format_snapshot(state: dict) -> str:
    global_kpi = state["global"]
    passengers = f"{global_kpi['voyageurs']:,}".replace(",", " ")
    lines = [
        f"État du réseau le {state['jour']} à {state['heure_simulee']} "
        f"(heure simulée) : {state['evenements_recus']} événements reçus "
        f"sur {state['circulations_prevues_jour']} circulations prévues, "
        f"{state['circulations_restantes']} restantes.",
        f"Régularité à 5 minutes : {_fr(global_kpi['regularite_5min_pct'])} % · "
        f"retard moyen {_fr(global_kpi['retard_moyen_min'])} min · "
        f"suppressions {global_kpi['suppressions']} "
        f"({_fr(global_kpi['taux_suppression_pct'], 2)} %) · "
        f"arrivées à 15 minutes et plus : "
        f"{state['arrivees_tres_en_retard']} · "
        f"voyageurs transportés {passengers}",
    ]
    if state["par_ligne"]:
        worst = state["par_ligne"][0]
        lines.append(
            f"Ligne la plus fragile à cet instant : {worst['line_code']} · "
            f"{worst['line_name']} "
            f"({_fr(worst['regularite_5min_pct'])} % de régularité sur "
            f"{worst['circulations']} circulations connues)."
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rejoue une journée de circulations minute par minute "
        "et affiche l'état du réseau à l'heure simulée."
    )
    parser.add_argument("--jour", help="journée à rejouer (AAAA-MM-JJ, "
                        "par défaut la dernière journée des données)")
    parser.add_argument("--heure", default=DEFAULT_CLOCK,
                        help=f"heure simulée HH:MM (défaut {DEFAULT_CLOCK})")
    parser.add_argument("--rejouer", action="store_true",
                        help="affiche l'état du réseau heure par heure")
    parser.add_argument("--base", default="donnees/pilotage_transport.db",
                        help="base SQLite du modèle en étoile")
    args = parser.parse_args(argv)

    try:
        if args.rejouer:
            day, _events = load_day_events(args.base, args.jour)
            print(f"Rejeu de la journée du {day} (flux simulé, "
                  "ingestion minute par minute) :")
            for checkpoint in hourly_checkpoints(args.base, day):
                kpi = checkpoint["global"]
                print(
                    f"  {checkpoint['heure_simulee']} · "
                    f"{checkpoint['evenements_recus']:>3} événements · "
                    f"régularité 5 min {_fr(kpi['regularite_5min_pct']):>5} % · "
                    f"suppressions {kpi['suppressions']} · "
                    f"arrivées très en retard "
                    f"{checkpoint['arrivees_tres_en_retard']}"
                )
        else:
            print(_format_snapshot(snapshot(args.base, args.jour, args.heure)))
    except ValueError as error:
        parser.exit(2, f"erreur : {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
