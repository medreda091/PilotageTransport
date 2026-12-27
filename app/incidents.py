"""Journal des incidents, construit au fil du flux simulé.

Le flux (app.realtime) donne les événements, les alertes
(app.alerts) disent quand la régularité décroche ; ce module tient le
journal que lirait le poste de régulation en fin de service : quels
incidents ont eu lieu, sur quelle ligne, à cause de quoi, combien de
circulations et de voyageurs ont été touchés, et lesquels sont encore
en cours à l'heure simulée.

Définition retenue, simple et explicable :

- un événement dégradé est une suppression annoncée ou une arrivée à
  15 minutes de retard et plus (le seuil « très en retard » du flux) ;
- les événements dégradés d'une même ligne séparés de 60 minutes au
  plus forment un seul incident : c'est un épisode, pas une liste de
  circulations isolées ;
- la cause dominante d'un incident est celle qui totalise le plus de
  minutes perdues (à égalité, celle du premier événement) ;
- la gravité est majeure dès deux suppressions, un retard de
  45 minutes ou quatre circulations touchées ; modérée dès une
  suppression, un retard de 30 minutes ou deux circulations
  touchées ; mineure sinon ;
- un incident est « en cours » tant que son dernier événement dégradé
  date de moins de 60 minutes à l'heure simulée, « clos » ensuite.

Les identifiants sont déterministes (INC-AAAAMMJJ-NN, dans l'ordre
chronologique) pour que le journal d'une journée rejouée soit toujours
le même. Données de démonstration : réseau fictif, journées simulées.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from app.realtime import DEFAULT_CLOCK, VERY_LATE_MINUTES, load_day_events, parse_clock

GAP_MINUTES = 60


def _is_degraded(event: dict) -> bool:
    return (event["type"] == "suppression"
            or (event["retard_min"] or 0) >= VERY_LATE_MINUTES)


def _severity(touched: int, cancellations: int, max_delay: int) -> str:
    if cancellations >= 2 or max_delay >= 45 or touched >= 4:
        return "majeure"
    if cancellations >= 1 or max_delay >= 30 or touched >= 2:
        return "modérée"
    return "mineure"


def _dominant_cause(events: list[dict]) -> str | None:
    """Cause totalisant le plus de minutes perdues dans l'incident."""
    minutes: Counter = Counter()
    for event in events:
        if event["cause"]:
            minutes[event["cause"]] += event["retard_min"] or 0
    if not minutes:
        return None
    # À égalité de minutes, la cause du premier événement concerné.
    best = max(minutes.values())
    for event in events:
        if event["cause"] and minutes[event["cause"]] == best:
            return event["cause"]
    return None


def build_incidents(events: list[dict], day: str, clock: str) -> dict:
    """Regroupe les événements dégradés reçus en incidents.

    ``events`` : événements de la journée (app.realtime.load_day_events),
    triés chronologiquement. Seuls les événements reçus à l'heure
    simulée entrent dans le journal, comme dans le flux.
    """
    deadline = parse_clock(day, clock)
    received = [
        event for event in events
        if event["heure_evenement"] <= deadline.isoformat(timespec="minutes")
    ]
    degraded = [event for event in received if _is_degraded(event)]

    # Regroupement par ligne : un nouvel événement dégradé prolonge
    # l'incident ouvert de sa ligne s'il survient dans les 60 minutes.
    episodes: list[list[dict]] = []
    open_by_line: dict[str, list[dict]] = {}
    for event in degraded:
        moment = datetime.fromisoformat(event["heure_evenement"])
        current = open_by_line.get(event["ligne"])
        if current is not None:
            last = datetime.fromisoformat(current[-1]["heure_evenement"])
            if moment - last <= timedelta(minutes=GAP_MINUTES):
                current.append(event)
                continue
        episode = [event]
        episodes.append(episode)
        open_by_line[event["ligne"]] = episode

    incidents = []
    for number, episode in enumerate(episodes, start=1):
        first, last = episode[0], episode[-1]
        cancellations = sum(1 for e in episode if e["type"] == "suppression")
        delays = [e["retard_min"] for e in episode if e["retard_min"] is not None]
        max_delay = max(delays) if delays else 0
        last_moment = datetime.fromisoformat(last["heure_evenement"])
        incidents.append({
            "id": f"INC-{day.replace('-', '')}-{number:02d}",
            "ligne": first["ligne"],
            "ligne_libelle": first["ligne_libelle"],
            "debut": first["heure_evenement"][11:16],
            "fin": last["heure_evenement"][11:16],
            "duree_min": int((last_moment - datetime.fromisoformat(
                first["heure_evenement"])).total_seconds() // 60),
            "statut": ("en cours"
                       if deadline - last_moment < timedelta(minutes=GAP_MINUTES)
                       else "clos"),
            "gravite": _severity(len(episode), cancellations, max_delay),
            "cause_dominante": _dominant_cause(episode),
            "circulations_touchees": len(episode),
            "suppressions": cancellations,
            "arrivees_tres_en_retard": len(episode) - cancellations,
            "retard_max_min": max_delay,
            "retard_moyen_min": (round(sum(delays) / len(delays), 1)
                                 if delays else 0.0),
            "minutes_perdues": sum(delays),
            "voyageurs_touches": sum(e["voyageurs"] for e in episode),
            "circulation_ids": [e["circulation_id"] for e in episode],
        })

    by_line = Counter(incident["ligne"] for incident in incidents)
    return {
        "jour": day,
        "heure_simulee": clock,
        "definition": {
            "seuil_tres_en_retard_min": VERY_LATE_MINUTES,
            "ecart_max_meme_incident_min": GAP_MINUTES,
        },
        "synthese": {
            "incidents": len(incidents),
            "en_cours": sum(1 for i in incidents if i["statut"] == "en cours"),
            "clos": sum(1 for i in incidents if i["statut"] == "clos"),
            "majeurs": sum(1 for i in incidents if i["gravite"] == "majeure"),
            "circulations_touchees": sum(
                i["circulations_touchees"] for i in incidents),
            "suppressions": sum(i["suppressions"] for i in incidents),
            "voyageurs_touches": sum(i["voyageurs_touches"] for i in incidents),
            "minutes_perdues": sum(i["minutes_perdues"] for i in incidents),
            "incidents_par_ligne": dict(sorted(by_line.items())),
        },
        "incidents": incidents,
    }


def incidents_snapshot(
    db_path: str | Path,
    day: str | None = None,
    clock: str = DEFAULT_CLOCK,
) -> dict:
    """Journal des incidents de la journée simulée, à l'heure dite."""
    day, events = load_day_events(db_path, day)
    return build_incidents(events, day, clock)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Journal des incidents du flux simulé : épisodes "
        "dégradés par ligne (suppressions et arrivées à 15 minutes et "
        "plus, regroupés à 60 minutes d'écart au plus)."
    )
    parser.add_argument("--jour", help="journée à journaliser (AAAA-MM-JJ, "
                        "par défaut la dernière journée des données)")
    parser.add_argument("--heure", default=DEFAULT_CLOCK,
                        help=f"heure simulée HH:MM (défaut {DEFAULT_CLOCK})")
    parser.add_argument("--base", default="donnees/pilotage_transport.db",
                        help="base SQLite du modèle en étoile")
    args = parser.parse_args(argv)

    try:
        result = incidents_snapshot(args.base, args.jour, args.heure)
    except ValueError as error:
        parser.exit(2, f"erreur : {error}\n")

    summary = result["synthese"]
    passengers = f"{summary['voyageurs_touches']:,}".replace(",", " ")
    print(f"Incidents le {result['jour']} à {result['heure_simulee']} "
          f"(heure simulée) : {summary['incidents']} "
          f"({summary['en_cours']} en cours, {summary['clos']} clos), "
          f"{summary['circulations_touchees']} circulations touchées, "
          f"{summary['suppressions']} suppressions, "
          f"{passengers} voyageurs touchés.")
    for incident in result["incidents"]:
        span = (incident["debut"] if incident["debut"] == incident["fin"]
                else f"{incident['debut']}-{incident['fin']}")
        print(f"  {incident['id']} [{incident['gravite']}, "
              f"{incident['statut']}] {span} "
              f"{incident['ligne']} · {incident['ligne_libelle']} : "
              f"{incident['circulations_touchees']} circulation(s) touchée(s), "
              f"{incident['suppressions']} suppression(s), "
              f"retard max {incident['retard_max_min']} min, "
              f"cause dominante : {incident['cause_dominante']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
