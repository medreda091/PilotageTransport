"""Comparaison semaine à semaine de la régularité.

Chaque semaine ISO (lundi au dimanche) porte les mêmes indicateurs que
le reste du projet — régularité à 5 minutes, retard moyen, taux de
suppression, voyageurs — et ses variations par rapport à la semaine
précédente. Les semaines partielles des bords du semestre sont
signalées et exclues des variations et de la synthèse : comparer
quatre jours à sept fausserait les volumes.

La lecture hebdomadaire complète la lecture mensuelle : un décrochage
qui commence en milieu de mois, comme celui de la Ligne des Cimes fin
mars, se voit à la semaine près au lieu d'être dilué dans la moyenne
du mois.

En ligne de commande :

    python3 -m app.weekly
    python3 -m app.weekly --ligne L4
    python3 -m app.weekly --dernieres 8
"""

from __future__ import annotations

import argparse
from pathlib import Path

from app.kpi import compute_kpis

DEFAULT_DB = "donnees/pilotage_transport.db"


def summarize_weeks(weeks: list[dict]) -> dict:
    """Synthèse des semaines complètes : dernière, extrêmes, ruptures."""
    complete = [week for week in weeks if week["semaine_complete"]]
    compared = [
        week for week in complete
        if week["variation_regularite_points"] is not None
    ]
    if not complete:
        return {
            "semaines": len(weeks),
            "semaines_completes": 0,
            "derniere_semaine_complete": None,
            "semaine_precedente_complete": None,
            "meilleure_semaine": None,
            "pire_semaine": None,
            "plus_forte_baisse": None,
            "plus_forte_hausse": None,
        }
    return {
        "semaines": len(weeks),
        "semaines_completes": len(complete),
        "derniere_semaine_complete": complete[-1],
        "semaine_precedente_complete": (
            complete[-2] if len(complete) > 1 else None
        ),
        "meilleure_semaine": max(
            complete, key=lambda week: week["regularite_5min_pct"]
        ),
        "pire_semaine": min(
            complete, key=lambda week: week["regularite_5min_pct"]
        ),
        "plus_forte_baisse": (
            min(compared,
                key=lambda week: week["variation_regularite_points"])
            if compared else None
        ),
        "plus_forte_hausse": (
            max(compared,
                key=lambda week: week["variation_regularite_points"])
            if compared else None
        ),
    }


def weekly_comparison(db_path: str | Path, line: str | None = None,
                      last: int | None = None) -> dict:
    """Série hebdomadaire du réseau ou d'une ligne, avec sa synthèse.

    ``last`` ne limite que les semaines affichées ; la synthèse porte
    toujours sur tout le semestre.
    """
    if last is not None and last < 1:
        raise ValueError("dernieres doit être un entier positif")
    kpis = compute_kpis(db_path, line=line)
    weeks = kpis["par_semaine"]
    scope = (
        kpis["filtres"]["perimetre"] if line
        else "Tout le réseau, janvier à juin 2026"
    )
    return {
        "perimetre": scope,
        "synthese": summarize_weeks(weeks),
        "semaines_affichees": weeks[-last:] if last else weeks,
    }


def _fmt(value: float, digits: int = 1) -> str:
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def _signed(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "—"
    sign = "+" if value > 0 else ""
    return f"{sign}{_fmt(value, digits)}"


def format_comparison(comparison: dict) -> str:
    """Comparaison hebdomadaire en texte, prête à lire dans un terminal."""
    summary = comparison["synthese"]
    lines = [
        f"Comparaison semaine à semaine — {comparison['perimetre']}",
        f"{summary['semaines']} semaines ISO, "
        f"{summary['semaines_completes']} complètes "
        f"(les partielles sont signalées et exclues des variations)",
        "",
    ]
    for week in comparison["semaines_affichees"]:
        partial = (
            "" if week["semaine_complete"]
            else f" (partielle, {week['jours_presents']} jours)"
        )
        lines.append(
            f"{week['semaine']} du {week['debut']} au {week['fin']}"
            f"{partial} : régularité 5 min "
            f"{_fmt(week['regularite_5min_pct'])} % "
            f"({_signed(week['variation_regularite_points'])} pt), "
            f"retard moyen {_fmt(week['retard_moyen_min'])} min "
            f"({_signed(week['variation_retard_moyen_min'])} min), "
            f"suppressions {_fmt(week['taux_suppression_pct'], 2)} % "
            f"({_signed(week['variation_suppression_points'], 2)} pt), "
            f"{_fmt(week['voyageurs'], 0)} voyageurs "
            f"({_signed(week['variation_voyageurs_pct'])} %), "
            f"{week['tendance']}"
        )
    latest = summary["derniere_semaine_complete"]
    if latest:
        previous = summary["semaine_precedente_complete"]
        best = summary["meilleure_semaine"]
        worst = summary["pire_semaine"]
        drop = summary["plus_forte_baisse"]
        lines += [
            "",
            f"Lecture : dernière semaine complète {latest['semaine']} à "
            f"{_fmt(latest['regularite_5min_pct'])} % de régularité "
            f"({_signed(latest['variation_regularite_points'])} pt contre "
            f"{previous['semaine'] if previous else '—'}), "
            f"{latest['tendance']}. Meilleure semaine complète : "
            f"{best['semaine']} ({_fmt(best['regularite_5min_pct'])} %) ; "
            f"pire : {worst['semaine']} "
            f"({_fmt(worst['regularite_5min_pct'])} %).",
        ]
        if drop:
            lines.append(
                f"Plus forte baisse d'une semaine à l'autre : "
                f"{drop['semaine']} "
                f"({_signed(drop['variation_regularite_points'])} pt, "
                f"retard moyen {_fmt(drop['retard_moyen_min'])} min)."
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Comparaison semaine à semaine de la régularité"
    )
    parser.add_argument("--ligne", help="code de ligne (ex. L4)")
    parser.add_argument("--dernieres", type=int,
                        help="nombre de semaines à afficher")
    parser.add_argument("--base", default=DEFAULT_DB,
                        help="chemin de la base SQLite")
    args = parser.parse_args(argv)
    try:
        comparison = weekly_comparison(
            args.base,
            line=args.ligne.strip().upper() if args.ligne else None,
            last=args.dernieres,
        )
    except ValueError as error:
        parser.error(str(error))
    print(format_comparison(comparison))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
