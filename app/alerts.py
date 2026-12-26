"""Alertes de seuil sur la régularité, au fil du flux simulé.

Le flux temps réel (app.realtime) dit où en est le réseau ; ce module
dit quand il faut s'inquiéter. Chaque heure pleine, la régularité à
5 minutes des trois dernières heures est évaluée pour le réseau entier
et pour chaque ligne :

- sous 60 % : alerte « vigilance » ;
- sous 50 % : alerte « critique ».

La fenêtre glissante de trois heures évite les alertes sur un
échantillon minuscule : une ligne ne voit qu'une à quatre arrivées par
heure dans les données simulées, un seuil horaire strict y serait du
bruit. Une alerte n'est émise qu'au franchissement du seuil (ou à
l'escalade vigilance → critique), pas répétée à chaque évaluation tant
que la situation dure ; elle se résout quand la fenêtre repasse
au-dessus de 60 %. Les définitions sont celles de app.kpi, les données
celles de la démonstration : réseau fictif, journées simulées.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from app.kpi import _regularity
from app.realtime import DEFAULT_CLOCK, load_day_events, parse_clock

WINDOW_HOURS = 3
VIGILANCE_PCT = 60.0
CRITICAL_PCT = 50.0
# Nombre minimal de circulations assurées dans la fenêtre pour évaluer
# un périmètre : en dessous, le pourcentage ne veut rien dire.
MIN_NETWORK_ASSURED = 15
MIN_LINE_ASSURED = 4

_LEVELS = {None: 0, "vigilance": 1, "critique": 2}


def _fr(value: float) -> str:
    """Nombre au format français (virgule décimale) pour les messages."""
    return f"{value:.1f}".replace(".", ",")


def _level(regularity_pct: float) -> str | None:
    if regularity_pct < CRITICAL_PCT:
        return "critique"
    if regularity_pct < VIGILANCE_PCT:
        return "vigilance"
    return None


def _scope_stats(events: list[dict]) -> dict:
    rows = [
        (event["retard_min"],
         1 if event["type"] == "suppression" else 0,
         event["voyageurs"])
        for event in events
    ]
    stats = _regularity(rows)
    stats["assurees"] = stats["circulations"] - stats["suppressions"]
    return stats


def evaluate_alerts(events: list[dict], day: str, clock: str) -> dict:
    """Évalue les seuils heure par heure, jusqu'à l'heure simulée.

    ``events`` : événements de la journée (app.realtime.load_day_events),
    triés chronologiquement. Seules les heures pleines déjà atteintes à
    l'heure simulée sont évaluées, sur la fenêtre des trois heures qui
    les précèdent.
    """
    deadline = parse_clock(day, clock)
    received = [
        event for event in events
        if event["heure_evenement"] <= deadline.isoformat(timespec="minutes")
    ]
    line_names = {event["ligne"]: event["ligne_libelle"] for event in events}

    alerts: list[dict] = []
    # État courant par périmètre : niveau en cours et heure de début.
    current: dict[str, dict] = {}
    evaluations = 0
    last_evaluation = None

    # Première évaluation à 6 h (fenêtre 3 h-6 h, début de service),
    # puis chaque heure pleine atteinte par l'heure simulée.
    for hour in range(6, 24):
        if f"{hour:02d}:00" > clock:
            break
        start = f"{day}T{hour - WINDOW_HOURS:02d}:00"
        end = f"{day}T{hour:02d}:00"
        window = [e for e in received if start <= e["heure_evenement"] < end]
        evaluations += 1
        last_evaluation = f"{hour:02d}:00"

        scopes = [("reseau", "Réseau entier", window, MIN_NETWORK_ASSURED)]
        for code in sorted(line_names):
            scopes.append((
                code,
                f"{code} · {line_names[code]}",
                [e for e in window if e["ligne"] == code],
                MIN_LINE_ASSURED,
            ))

        for scope, label, scope_events, minimum in scopes:
            stats = _scope_stats(scope_events)
            if stats["assurees"] < minimum:
                continue
            level = _level(stats["regularite_5min_pct"])
            previous = current.get(scope, {}).get("niveau")
            if _LEVELS[level] > _LEVELS[previous]:
                # Franchissement ou escalade : une seule alerte émise.
                since = current.get(scope, {}).get("depuis",
                                                   last_evaluation)
                alerts.append({
                    "declenchee_a": last_evaluation,
                    "fenetre": f"{hour - WINDOW_HOURS:02d}:00-{hour:02d}:00",
                    "perimetre": scope,
                    "libelle": label,
                    "niveau": level,
                    "regularite_5min_pct": stats["regularite_5min_pct"],
                    "seuil_pct": (CRITICAL_PCT if level == "critique"
                                  else VIGILANCE_PCT),
                    "circulations_assurees": stats["assurees"],
                    "suppressions_fenetre": stats["suppressions"],
                    "message": (
                        f"{label} : régularité à 5 minutes de "
                        f"{_fr(stats['regularite_5min_pct'])} % sur "
                        f"{hour - WINDOW_HOURS:02d} h-{hour:02d} h "
                        f"({stats['assurees']} circulations assurées), "
                        f"sous le seuil "
                        f"{'critique' if level == 'critique' else 'de vigilance'} "
                        f"de {CRITICAL_PCT if level == 'critique' else VIGILANCE_PCT:.0f} %."
                    ),
                })
                current[scope] = {"niveau": level, "depuis": since,
                                  "libelle": label}
            elif level is None:
                current.pop(scope, None)
            elif scope in current:
                # Toujours sous le seuil, sans escalade : on garde
                # l'heure de début, le niveau suit la fenêtre.
                current[scope]["niveau"] = level
            # Valeurs de la dernière fenêtre évaluée, pour les actives.
            if scope in current:
                current[scope].update({
                    "regularite_5min_pct": stats["regularite_5min_pct"],
                    "circulations_assurees": stats["assurees"],
                    "suppressions_fenetre": stats["suppressions"],
                    "fenetre": f"{hour - WINDOW_HOURS:02d}:00-{hour:02d}:00",
                })

    active = [
        {
            "perimetre": scope,
            "libelle": state["libelle"],
            "niveau": state["niveau"],
            "depuis": state["depuis"],
            "fenetre": state["fenetre"],
            "regularite_5min_pct": state["regularite_5min_pct"],
            "circulations_assurees": state["circulations_assurees"],
            "suppressions_fenetre": state["suppressions_fenetre"],
        }
        for scope, state in current.items()
    ]
    active.sort(key=lambda item: (-_LEVELS[item["niveau"]],
                                  item["regularite_5min_pct"]))
    return {
        "jour": day,
        "heure_simulee": clock,
        "seuils": {
            "fenetre_heures": WINDOW_HOURS,
            "vigilance_pct": VIGILANCE_PCT,
            "critique_pct": CRITICAL_PCT,
            "min_assurees_reseau": MIN_NETWORK_ASSURED,
            "min_assurees_ligne": MIN_LINE_ASSURED,
        },
        "evaluations": evaluations,
        "derniere_evaluation": last_evaluation,
        "alertes_actives": active,
        "alertes_declenchees": alerts,
    }


def alerts_snapshot(
    db_path: str | Path,
    day: str | None = None,
    clock: str = DEFAULT_CLOCK,
) -> dict:
    """Alertes de la journée simulée, évaluées jusqu'à l'heure dite."""
    day, events = load_day_events(db_path, day)
    return evaluate_alerts(events, day, clock)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Alertes de seuil sur la régularité horaire du flux "
        "simulé : vigilance sous 60 %, critique sous 50 %, fenêtre "
        "glissante de trois heures évaluée chaque heure."
    )
    parser.add_argument("--jour", help="journée à évaluer (AAAA-MM-JJ, "
                        "par défaut la dernière journée des données)")
    parser.add_argument("--heure", default=DEFAULT_CLOCK,
                        help=f"heure simulée HH:MM (défaut {DEFAULT_CLOCK})")
    parser.add_argument("--base", default="donnees/pilotage_transport.db",
                        help="base SQLite du modèle en étoile")
    args = parser.parse_args(argv)

    try:
        result = alerts_snapshot(args.base, args.jour, args.heure)
    except ValueError as error:
        parser.exit(2, f"erreur : {error}\n")

    print(f"Alertes de régularité le {result['jour']} à "
          f"{result['heure_simulee']} (heure simulée, "
          f"{result['evaluations']} évaluations horaires, dernière à "
          f"{result['derniere_evaluation']}) :")
    if result["alertes_actives"]:
        for alert in result["alertes_actives"]:
            print(f"  [{alert['niveau']}] {alert['libelle']} : "
                  f"{_fr(alert['regularite_5min_pct'])} % sur "
                  f"{alert['fenetre'][:2]} h-{alert['fenetre'][6:8]} h, "
                  f"en alerte depuis {alert['depuis']}")
    else:
        print("  aucune alerte active")
    print(f"Alertes déclenchées depuis le début du service : "
          f"{len(result['alertes_declenchees'])}")
    for alert in result["alertes_declenchees"]:
        print(f"  {alert['declenchee_a']} [{alert['niveau']}] "
              f"{alert['message']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
