"""Rapport hebdomadaire automatique en Markdown.

Le rapport de comité de la semaine : mêmes définitions que le tableau
de bord, l'API et les vues SQL, mais figées dans un document Markdown
prêt à partager. Par défaut, la dernière semaine complète des données
est rapportée ; une semaine précise se demande au format ``2026-S14``
(ou ``S14``). Les semaines partielles des bords du semestre peuvent
être rapportées, mais elles sont signalées comme telles et aucune
variation n'est calculée contre une semaine de longueur différente.

Contenu : synthèse chiffrée, indicateurs du réseau contre la semaine
précédente, détail par ligne (état aux seuils des alertes : critique
sous 50 % de régularité à 5 minutes, vigilance sous 60 %), causes de
retard, gares de destination, pointe contre creuse et points de
vigilance déduits des chiffres. Pour la dernière semaine complète,
les prévisions de retard des sept jours suivant les données ferment
le rapport ; pour une semaine passée, elles n'auraient pas de sens et
sont omises.

En ligne de commande :

    python3 -m app.weekly_report
    python3 -m app.weekly_report --semaine 2026-S14
    python3 -m app.weekly_report --afficher
"""

from __future__ import annotations

import argparse
import re
import sqlite3
from datetime import date
from pathlib import Path

from app.kpi import _by_cause, _by_station, _by_week, _regularity, _tuples
from app.kpi import compute_kpis

DEFAULT_DB = "donnees/pilotage_transport.db"
DEFAULT_OUTPUT_DIR = "rapports"

# Mêmes seuils que les alertes et la carte du réseau.
CRITICAL_BELOW_PCT = 50.0
WATCH_BELOW_PCT = 60.0

MONTH_LABELS = [
    "janvier", "février", "mars", "avril", "mai", "juin", "juillet",
    "août", "septembre", "octobre", "novembre", "décembre",
]

_WEEK_SPEC = re.compile(r"^(?:(\d{4})-)?[Ss](\d{1,2})$")


def _load_facts(db_path: str | Path) -> list:
    """Faits du modèle en étoile, avec les libellés des dimensions."""
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        return connection.execute(
            "SELECT f.*, l.line_name, "
            "s.station_name AS destination_name, s.zone AS destination_zone, "
            "c.cause_label, c.cause_family "
            "FROM fact_circulation f "
            "JOIN dim_line l ON l.line_code = f.line_code "
            "JOIN dim_station s ON s.station_code = f.destination_code "
            "LEFT JOIN dim_cause c ON c.cause_code = f.cause_code"
        ).fetchall()
    finally:
        connection.close()


def _select_week(weeks: list[dict], spec: str | None) -> dict:
    """Semaine demandée, ou dernière semaine complète par défaut."""
    if spec is None:
        complete = [week for week in weeks if week["semaine_complete"]]
        return complete[-1] if complete else weeks[-1]
    match = _WEEK_SPEC.match(spec.strip())
    if not match:
        raise ValueError(
            f"semaine illisible : {spec} (format attendu : 2026-S14 ou S14)"
        )
    year = int(match.group(1)) if match.group(1) else None
    week_number = int(match.group(2))
    for week in weeks:
        if week["semaine_iso"] != week_number:
            continue
        if year is not None and week["annee_iso"] != year:
            continue
        return week
    raise ValueError(
        f"semaine inconnue : {spec} "
        f"(semaines disponibles : {weeks[0]['semaine']} à "
        f"{weeks[-1]['semaine']})"
    )


def _line_state(entry: dict) -> str:
    """État d'une ligne aux seuils des alertes de régularité."""
    assured = entry["circulations"] - entry["suppressions"]
    if not assured:
        return "sans données"
    regularity = entry["regularite_5min_pct"]
    if regularity < CRITICAL_BELOW_PCT:
        return "critique"
    if regularity < WATCH_BELOW_PCT:
        return "vigilance"
    return "fluide"


def _by_line_for_week(facts, week: dict) -> list[dict]:
    """Indicateurs de chaque ligne sur la semaine, pire régularité d'abord."""
    result = []
    for code in sorted({row["line_code"] for row in facts}):
        rows = [row for row in facts if row["line_code"] == code]
        entry = next(
            item for item in _by_week(rows)
            if item["semaine"] == week["semaine"]
        )
        result.append({
            "line_code": code,
            "line_name": rows[0]["line_name"],
            "etat": _line_state(entry),
            **entry,
        })
    result.sort(key=lambda item: item["regularite_5min_pct"])
    return result


def _watch_points(week: dict, by_line: list[dict], by_cause: list[dict],
                  by_station: list[dict]) -> list[str]:
    """Points de vigilance déduits des chiffres de la semaine."""
    points = []
    for line in by_line:
        if line["etat"] in ("critique", "vigilance"):
            points.append(
                f"{line['line_code']} · {line['line_name']} en "
                f"{line['etat']} : {_fmt(line['regularite_5min_pct'])} % de "
                f"régularité à 5 minutes, retard moyen "
                f"{_fmt(line['retard_moyen_min'])} min, suppressions "
                f"{_fmt(line['taux_suppression_pct'], 2)} %."
            )
    drops = [
        line for line in by_line
        if line["variation_regularite_points"] is not None
        and line["variation_regularite_points"] <= -3
    ]
    if drops:
        worst_drop = min(
            drops, key=lambda line: line["variation_regularite_points"]
        )
        points.append(
            f"Plus forte baisse de la semaine : {worst_drop['line_code']} · "
            f"{worst_drop['line_name']}, "
            f"{_signed(worst_drop['variation_regularite_points'])} points de "
            f"régularité contre la semaine précédente."
        )
    if by_cause:
        top = by_cause[0]
        points.append(
            f"Cause dominante : « {top['cause_label']} », "
            f"{_fmt(top['part_minutes_pct'])} % des minutes perdues "
            f"({top['circulations_touchees']} circulations touchées)."
        )
    if by_station:
        worst_station = by_station[0]
        points.append(
            f"Gare de destination la plus touchée : "
            f"{worst_station['station_name']}, retard moyen "
            f"{_fmt(worst_station['retard_moyen_min'])} min "
            f"({_signed(worst_station['ecart_retard_moyen_min'])} min contre "
            f"le réseau sur la semaine)."
        )
    if week["variation_suppression_points"] is not None and (
        week["variation_suppression_points"] >= 0.5
    ):
        points.append(
            f"Suppressions en hausse : {_fmt(week['taux_suppression_pct'], 2)} % "
            f"des circulations prévues "
            f"({_signed(week['variation_suppression_points'], 2)} point contre "
            f"la semaine précédente)."
        )
    if not points:
        points.append(
            "Aucune ligne sous le seuil de vigilance cette semaine."
        )
    return points


def build_weekly_report(db_path: str | Path,
                        week_spec: str | None = None) -> dict:
    """Rapport hebdomadaire structuré, prêt à rendre en Markdown."""
    kpis = compute_kpis(db_path)
    weeks = kpis["par_semaine"]
    week = _select_week(weeks, week_spec)
    index = weeks.index(week)
    previous = weeks[index - 1] if index > 0 else None
    comparable = (
        previous is not None
        and week["semaine_complete"]
        and previous["semaine_complete"]
    )

    facts = _load_facts(db_path)
    week_facts = [
        row for row in facts
        if week["debut"] <= row["date_key"] <= week["fin"]
    ]
    by_line = _by_line_for_week(facts, week)
    by_cause = _by_cause(week_facts)
    by_station = _by_station(week_facts)

    complete = [item for item in weeks if item["semaine_complete"]]
    is_latest_complete = bool(complete) and week is complete[-1]
    forecast = None
    if is_latest_complete:
        previsions = kpis["previsions"]
        forecast = {
            "horizon": previsions["horizon"],
            "cellules_a_risque": previsions["par_ligne_tranche"][:3],
            "validation": previsions["validation"],
        }

    return {
        "semaine": week,
        "semaine_precedente": previous if comparable else None,
        "par_ligne": by_line,
        "par_cause": by_cause,
        "par_gare": by_station,
        "pointe": _regularity(
            _tuples([row for row in week_facts if row["is_peak"]])
        ),
        "creuse": _regularity(
            _tuples([row for row in week_facts if not row["is_peak"]])
        ),
        "points_vigilance": _watch_points(
            week, by_line, by_cause, by_station
        ),
        "previsions": forecast,
    }


def _fmt(value: float, digits: int = 1) -> str:
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def _signed(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "—"
    sign = "+" if value > 0 else ""
    return f"{sign}{_fmt(value, digits)}"


def _french_date(iso_date: str) -> str:
    day = date.fromisoformat(iso_date)
    label = "1er" if day.day == 1 else str(day.day)
    return f"{label} {MONTH_LABELS[day.month - 1]} {day.year}"


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def render_markdown(report: dict) -> str:
    """Rapport hebdomadaire en Markdown, prêt à partager."""
    week = report["semaine"]
    previous = report["semaine_precedente"]
    partial = "" if week["semaine_complete"] else (
        f" (semaine partielle, {week['jours_presents']} jours présents "
        f"dans les données)"
    )
    lines = [
        f"# Rapport hebdomadaire — {week['semaine']}",
        "",
        f"Réseau Horizon, du {_french_date(week['debut'])} au "
        f"{_french_date(week['fin'])}{partial}.",
        "",
        "> Données de démonstration entièrement simulées (réseau fictif "
        "Horizon) : ce rapport illustre la méthode, ce ne sont pas les "
        "chiffres d'un exploitant réel.",
        "",
        "## Synthèse",
        "",
    ]
    if previous is not None:
        lines.append(
            f"Régularité à 5 minutes de "
            f"**{_fmt(week['regularite_5min_pct'])} %** "
            f"({_signed(week['variation_regularite_points'])} point contre "
            f"{previous['semaine']}, tendance : {week['tendance']}), retard "
            f"moyen {_fmt(week['retard_moyen_min'])} min, suppressions "
            f"{_fmt(week['taux_suppression_pct'], 2)} % et "
            f"{_fmt(week['voyageurs'], 0)} voyageurs transportés sur "
            f"{_fmt(week['circulations'], 0)} circulations prévues."
        )
    else:
        lines.append(
            f"Régularité à 5 minutes de "
            f"**{_fmt(week['regularite_5min_pct'])} %**, retard moyen "
            f"{_fmt(week['retard_moyen_min'])} min, suppressions "
            f"{_fmt(week['taux_suppression_pct'], 2)} % et "
            f"{_fmt(week['voyageurs'], 0)} voyageurs transportés sur "
            f"{_fmt(week['circulations'], 0)} circulations prévues. "
            f"Pas de semaine complète précédente comparable : aucune "
            f"variation n'est calculée."
        )

    lines += [
        "",
        "## Indicateurs du réseau",
        "",
        "| Indicateur | Semaine | Semaine précédente | Variation |",
        "|---|---:|---:|---:|",
    ]
    indicators = [
        ("Régularité à 5 minutes (%)", "regularite_5min_pct", 1, " pt"),
        ("Régularité à 15 minutes (%)", "regularite_15min_pct", 1, " pt"),
        ("Circulations à l'heure (%)", "a_l_heure_pct", 1, " pt"),
        ("Retard moyen (min)", "retard_moyen_min", 1, " min"),
        ("Retard médian (min)", "retard_median_min", 1, " min"),
        ("Retard p95 (min)", "retard_p95_min", 1, " min"),
        ("Taux de suppression (%)", "taux_suppression_pct", 2, " pt"),
        ("Circulations prévues", "circulations", 0, ""),
        ("Suppressions", "suppressions", 0, ""),
        ("Voyageurs transportés", "voyageurs", 0, ""),
    ]
    for label, key, digits, unit in indicators:
        if previous is not None:
            variation = (
                f"{_signed(week[key] - previous[key], digits)}{unit}"
            )
            lines.append(
                f"| {label} | {_fmt(week[key], digits)} | "
                f"{_fmt(previous[key], digits)} | {variation} |"
            )
        else:
            lines.append(
                f"| {label} | {_fmt(week[key], digits)} | — | — |"
            )

    lines += [
        "",
        "## Détail par ligne",
        "",
        "État aux seuils des alertes : critique sous 50 % de régularité "
        "à 5 minutes, vigilance entre 50 et 60 %, fluide à 60 % et plus.",
        "",
        "| Ligne | État | Régularité 5 min (%) | Variation (pt) | "
        "Retard moyen (min) | Suppressions (%) | Circulations | "
        "Voyageurs |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for line in report["par_ligne"]:
        lines.append(
            f"| {line['line_code']} · {_cell(line['line_name'])} | "
            f"{line['etat']} | {_fmt(line['regularite_5min_pct'])} | "
            f"{_signed(line['variation_regularite_points'])} | "
            f"{_fmt(line['retard_moyen_min'])} | "
            f"{_fmt(line['taux_suppression_pct'], 2)} | "
            f"{_fmt(line['circulations'], 0)} | "
            f"{_fmt(line['voyageurs'], 0)} |"
        )

    lines += [
        "",
        "## Causes de retard",
        "",
        "| Cause | Famille | Minutes perdues | Part (%) | "
        "Circulations touchées | Suppressions |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for cause in report["par_cause"]:
        lines.append(
            f"| {_cell(cause['cause_label'])} | "
            f"{_cell(cause['cause_family'])} | "
            f"{_fmt(cause['minutes_perdues'], 0)} | "
            f"{_fmt(cause['part_minutes_pct'])} | "
            f"{_fmt(cause['circulations_touchees'], 0)} | "
            f"{_fmt(cause['suppressions'], 0)} |"
        )

    lines += [
        "",
        "## Gares de destination",
        "",
        "Seuls les terminus sont classés : les faits portent l'origine "
        "et la destination de chaque circulation, pas d'heure d'arrivée "
        "aux gares intermédiaires.",
        "",
        "| Rang | Gare | Retard moyen (min) | Écart au réseau (min) | "
        "Régularité 5 min (%) | Arrivées à 15 min et plus |",
        "|---:|---|---:|---:|---:|---:|",
    ]
    for station in report["par_gare"]:
        lines.append(
            f"| {station['rang']} | {_cell(station['station_name'])} | "
            f"{_fmt(station['retard_moyen_min'])} | "
            f"{_signed(station['ecart_retard_moyen_min'])} | "
            f"{_fmt(station['regularite_5min_pct'])} | "
            f"{_fmt(station['arrivees_tres_en_retard'], 0)} |"
        )

    peak, off_peak = report["pointe"], report["creuse"]
    lines += [
        "",
        "## Pointe contre creuse",
        "",
        f"En heure de pointe, la régularité à 5 minutes est de "
        f"{_fmt(peak['regularite_5min_pct'])} % (retard moyen "
        f"{_fmt(peak['retard_moyen_min'])} min, "
        f"{_fmt(peak['circulations'], 0)} circulations), contre "
        f"{_fmt(off_peak['regularite_5min_pct'])} % en heure creuse "
        f"(retard moyen {_fmt(off_peak['retard_moyen_min'])} min, "
        f"{_fmt(off_peak['circulations'], 0)} circulations).",
        "",
        "## Points de vigilance",
        "",
    ]
    lines += [f"- {point}" for point in report["points_vigilance"]]

    forecast = report["previsions"]
    if forecast is not None:
        horizon = forecast["horizon"]
        lines += [
            "",
            "## Prévisions pour la semaine suivante",
            "",
            f"Retard moyen prévu du {_french_date(horizon['debut'])} au "
            f"{_french_date(horizon['fin'])} (niveau récent 28 jours × "
            f"indice de tranche × indice du jour ; rétro-test à "
            f"{_fmt(forecast["validation"]['erreur_moyenne_absolue_min'], 2)} "
            f"min d'erreur moyenne). Cellules les plus à risque :",
            "",
        ]
        for cell in forecast["cellules_a_risque"]:
            lines.append(
                f"- {cell['line_code']} · {cell['line_name']}, "
                f"{cell['tranche_label'].lower()} : "
                f"{_fmt(cell['retard_moyen_prevu_min'])} min prévues "
                f"(fourchette {_fmt(cell['fourchette_basse_min'])}-"
                f"{_fmt(cell['fourchette_haute_min'])} min)."
            )

    lines += [
        "",
        "## Méthode",
        "",
        "Régularité à 5 minutes : part des circulations assurées "
        "arrivées avec strictement moins de 5 minutes de retard. "
        "Retard moyen, médian et p95 : circulations assurées seulement. "
        "Taux de suppression : circulations supprimées sur circulations "
        "prévues. Mêmes définitions que le tableau de bord, l'API REST "
        "et les vues PostgreSQL du projet.",
        "",
    ]
    return "\n".join(lines)


def write_weekly_report(db_path: str | Path,
                        week_spec: str | None = None,
                        output: str | Path | None = None,
                        output_dir: str | Path = DEFAULT_OUTPUT_DIR,
                        ) -> Path:
    """Écrit le rapport Markdown et renvoie son chemin."""
    report = build_weekly_report(db_path, week_spec)
    if output is None:
        output = (
            Path(output_dir)
            / f"rapport-hebdomadaire-{report['semaine']['semaine']}.md"
        )
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_markdown(report), encoding="utf-8")
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rapport hebdomadaire automatique en Markdown"
    )
    parser.add_argument("--semaine",
                        help="semaine ISO (ex. 2026-S14 ou S14) ; "
                             "par défaut la dernière semaine complète")
    parser.add_argument("--sortie", help="fichier Markdown à écrire")
    parser.add_argument("--dossier", default=DEFAULT_OUTPUT_DIR,
                        help="dossier du rapport (si --sortie absent)")
    parser.add_argument("--afficher", action="store_true",
                        help="afficher le rapport sans l'écrire")
    parser.add_argument("--base", default=DEFAULT_DB,
                        help="chemin de la base SQLite")
    args = parser.parse_args(argv)
    try:
        if args.afficher:
            print(render_markdown(
                build_weekly_report(args.base, args.semaine)
            ))
            return 0
        path = write_weekly_report(
            args.base, args.semaine,
            output=args.sortie, output_dir=args.dossier,
        )
        report = build_weekly_report(args.base, args.semaine)
    except ValueError as error:
        parser.error(str(error))
    week = report["semaine"]
    print(
        f"Rapport hebdomadaire {week['semaine']} écrit dans {path} "
        f"(régularité 5 min {_fmt(week['regularite_5min_pct'])} %, "
        f"retard moyen {_fmt(week['retard_moyen_min'])} min)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
