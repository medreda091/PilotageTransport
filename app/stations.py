"""Classement des gares de destination par retard moyen.

Les faits ne portent que l'origine et la destination de chaque
circulation : le classement porte donc sur les gares de destination
(les terminus des lignes), pas sur les gares intermédiaires du plan
schématique, qui n'ont pas d'heure d'arrivée dans les données.

Mêmes définitions que les KPI de l'historique : retard moyen, médian et
p95 sur les circulations assurées, suppressions suivies à part, écart
mesuré contre le retard moyen du périmètre choisi.

En ligne de commande :

    python3 -m app.stations
    python3 -m app.stations --mois 5
    python3 -m app.stations --ligne L4 --limite 3
"""

from __future__ import annotations

import argparse
from pathlib import Path

from app.kpi import compute_kpis

DEFAULT_DB = "donnees/pilotage_transport.db"


def station_ranking(db_path: str | Path, line: str | None = None,
                    month: int | None = None,
                    limit: int | None = None) -> dict:
    """Classement des gares de destination sur le périmètre demandé."""
    if limit is not None and limit < 1:
        raise ValueError("limite doit être un entier positif")
    kpis = compute_kpis(db_path, line=line, month=month)
    stations = kpis["par_gare"]
    return {
        "perimetre": kpis["filtres"]["perimetre"],
        "retard_moyen_perimetre_min": kpis["global"]["retard_moyen_min"],
        "gares_classees": len(stations),
        "classement": stations[:limit] if limit else stations,
    }


def _fmt(value: float, digits: int = 1) -> str:
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def format_ranking(ranking: dict) -> str:
    """Classement en texte, prêt à lire dans un terminal."""
    lines = [
        f"Classement des gares de destination par retard moyen — "
        f"{ranking['perimetre']}",
        f"Retard moyen du périmètre : "
        f"{_fmt(ranking['retard_moyen_perimetre_min'])} min · "
        f"{ranking['gares_classees']} gare(s) de destination classée(s)",
        "",
    ]
    for station in ranking["classement"]:
        gap = station["ecart_retard_moyen_min"]
        sign = "+" if gap > 0 else ""
        lines.append(
            f"{station['rang']}. {station['station_name']} "
            f"({station['zone']}) : retard moyen "
            f"{_fmt(station['retard_moyen_min'])} min "
            f"({sign}{_fmt(gap)} min vs périmètre), médian "
            f"{_fmt(station['retard_median_min'], 0)} min, p95 "
            f"{_fmt(station['retard_p95_min'], 0)} min, régularité 5 min "
            f"{_fmt(station['regularite_5min_pct'])} %, "
            f"{_fmt(station['arrivees_tres_en_retard'], 0)} arrivées à "
            f"15 min et plus "
            f"({_fmt(station['part_arrivees_tres_en_retard_pct'])} % du "
            f"périmètre), suppressions "
            f"{_fmt(station['taux_suppression_pct'], 2)} %, "
            f"{_fmt(station['circulations'], 0)} circulations"
        )
    if ranking["classement"]:
        worst = ranking["classement"][0]
        lines += [
            "",
            f"Lecture : {worst['station_name']} concentre le retard "
            f"d'arrivée le plus élevé du périmètre "
            f"({_fmt(worst['retard_moyen_min'])} min en moyenne, "
            f"{_fmt(worst['part_arrivees_tres_en_retard_pct'])} % des "
            f"arrivées à 15 minutes et plus).",
        ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Classement des gares de destination par retard moyen"
    )
    parser.add_argument("--ligne", help="code de ligne (ex. L4)")
    parser.add_argument("--mois", type=int, help="numéro de mois (ex. 5)")
    parser.add_argument("--limite", type=int,
                        help="nombre de gares à afficher")
    parser.add_argument("--base", default=DEFAULT_DB,
                        help="chemin de la base SQLite")
    args = parser.parse_args(argv)
    try:
        ranking = station_ranking(
            args.base,
            line=args.ligne.strip().upper() if args.ligne else None,
            month=args.mois,
            limit=args.limite,
        )
    except ValueError as error:
        parser.error(str(error))
    print(format_ranking(ranking))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
