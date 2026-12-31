"""Indicateurs métier du réseau, calculés depuis le modèle en étoile.

Définitions partagées avec les vues SQL et les mesures DAX :
- régularité à 5 minutes : part des circulations assurées (non supprimées)
  arrivées avec strictement moins de 5 minutes de retard ;
- taux de suppression : circulations supprimées sur circulations prévues ;
- retard moyen, médian et p95 : uniquement sur les circulations assurées.
"""

from __future__ import annotations

import sqlite3
import statistics
from datetime import date, timedelta
from pathlib import Path

from app.forecast import compute_forecast


def _percentile(values: list[int], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round(pct / 100 * (len(ordered) - 1))))
    return float(ordered[index])


def _regularity(rows: list[tuple]) -> dict:
    """rows : liste de (delay_minutes, cancelled, passengers)."""
    total = len(rows)
    cancelled = sum(1 for _d, c, _p in rows if c)
    delays = [d for d, c, _p in rows if not c and d is not None]
    assured = len(delays)
    return {
        "circulations": total,
        "suppressions": cancelled,
        "taux_suppression_pct": round(100 * cancelled / total, 2) if total else 0.0,
        "regularite_5min_pct": round(
            100 * sum(1 for d in delays if d < 5) / assured, 1
        ) if assured else 0.0,
        "regularite_15min_pct": round(
            100 * sum(1 for d in delays if d < 15) / assured, 1
        ) if assured else 0.0,
        "a_l_heure_pct": round(100 * sum(1 for d in delays if d <= 1) / assured, 1)
        if assured else 0.0,
        "retard_moyen_min": round(statistics.fmean(delays), 1) if delays else 0.0,
        "retard_median_min": float(statistics.median(delays)) if delays else 0.0,
        "retard_p95_min": _percentile(delays, 95),
        "voyageurs": sum(p for _d, _c, p in rows),
    }


def _tuples(rows):
    return [(r["delay_minutes"], r["cancelled"], r["passengers"]) for r in rows]


def _by_line(facts):
    result = []
    for code in sorted({r["line_code"] for r in facts}):
        rows = [r for r in facts if r["line_code"] == code]
        result.append(
            {"line_code": code, "line_name": rows[0]["line_name"],
             **_regularity(_tuples(rows))}
        )
    result.sort(key=lambda item: item["regularite_5min_pct"])
    return result


def _by_month(facts):
    result = []
    for month in sorted({r["month"] for r in facts}):
        rows = [r for r in facts if r["month"] == month]
        result.append(
            {"month": month, "month_label": rows[0]["month_label"],
             **_regularity(_tuples(rows))}
        )
    return result


def _by_week(facts):
    """Comparaison semaine à semaine, semaines ISO du lundi au dimanche.

    Chaque semaine porte les mêmes indicateurs que le reste du projet et
    ses variations par rapport à la semaine précédente (régularité en
    points, retard moyen en minutes, suppressions en points, voyageurs
    en %). Les semaines partielles des bords du semestre — la première
    commence un jeudi, la dernière s'arrête un mardi — sont signalées
    et exclues des variations : comparer quatre jours à sept fausserait
    les volumes, et la tendance ne se lit que de semaine complète à
    semaine complète. Tendance : amélioration à partir de +1 point de
    régularité, dégradation à partir de -1 point, stable entre les deux.
    """
    grouped: dict[date, list] = {}
    for row in facts:
        day = date.fromisoformat(row["date_key"])
        monday = day - timedelta(days=day.weekday())
        grouped.setdefault(monday, []).append(row)

    result = []
    previous = None
    for monday in sorted(grouped):
        rows = grouped[monday]
        iso_year, iso_week, _weekday = monday.isocalendar()
        days_present = len({row["date_key"] for row in rows})
        entry = {
            "semaine": f"{iso_year}-S{iso_week:02d}",
            "annee_iso": iso_year,
            "semaine_iso": iso_week,
            "debut": monday.isoformat(),
            "fin": (monday + timedelta(days=6)).isoformat(),
            "jours_presents": days_present,
            "semaine_complete": days_present == 7,
            **_regularity(_tuples(rows)),
        }
        comparable = (
            entry["semaine_complete"]
            and previous is not None
            and previous["semaine_complete"]
        )
        if comparable:
            entry["variation_regularite_points"] = round(
                entry["regularite_5min_pct"]
                - previous["regularite_5min_pct"], 1
            )
            entry["variation_retard_moyen_min"] = round(
                entry["retard_moyen_min"] - previous["retard_moyen_min"], 1
            )
            entry["variation_suppression_points"] = round(
                entry["taux_suppression_pct"]
                - previous["taux_suppression_pct"], 2
            )
            entry["variation_voyageurs_pct"] = round(
                100 * (entry["voyageurs"] - previous["voyageurs"])
                / previous["voyageurs"], 1
            ) if previous["voyageurs"] else 0.0
            delta = entry["variation_regularite_points"]
            entry["tendance"] = (
                "amélioration" if delta >= 1
                else "dégradation" if delta <= -1
                else "stable"
            )
        else:
            entry["variation_regularite_points"] = None
            entry["variation_retard_moyen_min"] = None
            entry["variation_suppression_points"] = None
            entry["variation_voyageurs_pct"] = None
            entry["tendance"] = (
                "semaine partielle" if not entry["semaine_complete"]
                else "sans semaine complète précédente"
            )
        result.append(entry)
        previous = entry
    return result


def _by_cause(facts):
    causes = {}
    for row in facts:
        if not row["cause_label"]:
            continue
        entry = causes.setdefault(
            row["cause_label"],
            {"cause_label": row["cause_label"],
             "cause_family": row["cause_family"],
             "circulations_touchees": 0, "minutes_perdues": 0,
             "suppressions": 0},
        )
        entry["circulations_touchees"] += 1
        entry["minutes_perdues"] += row["delay_minutes"] or 0
        entry["suppressions"] += row["cancelled"]
    result = sorted(causes.values(), key=lambda c: -c["minutes_perdues"])
    total_minutes = sum(c["minutes_perdues"] for c in result) or 1
    for entry in result:
        entry["part_minutes_pct"] = round(
            100 * entry["minutes_perdues"] / total_minutes, 1
        )
    return result


def _by_station(facts):
    """Classement des gares de destination par retard moyen décroissant.

    Les faits ne portent que l'origine et la destination de chaque
    circulation : seules les gares de destination (les terminus des
    lignes) peuvent être classées, les gares intermédiaires du plan
    schématique n'ont pas d'heure d'arrivée dans les données. Le retard
    moyen suit la définition commune (circulations assurées seulement,
    suppressions suivies à part) ; l'écart est mesuré contre le retard
    moyen du périmètre entier.
    """
    scope_mean = _regularity(_tuples(facts))["retard_moyen_min"]
    total_late = sum(
        1 for row in facts
        if not row["cancelled"] and (row["delay_minutes"] or 0) >= 15
    )
    result = []
    for code in sorted({r["destination_code"] for r in facts}):
        rows = [r for r in facts if r["destination_code"] == code]
        late = sum(
            1 for row in rows
            if not row["cancelled"] and (row["delay_minutes"] or 0) >= 15
        )
        entry = {
            "station_code": code,
            "station_name": rows[0]["destination_name"],
            "zone": rows[0]["destination_zone"],
            **_regularity(_tuples(rows)),
            "arrivees_tres_en_retard": late,
            "part_arrivees_tres_en_retard_pct": round(
                100 * late / total_late, 1
            ) if total_late else 0.0,
        }
        entry["ecart_retard_moyen_min"] = round(
            entry["retard_moyen_min"] - scope_mean, 1
        )
        result.append(entry)
    result.sort(
        key=lambda item: (
            -item["retard_moyen_min"],
            item["regularite_5min_pct"],
            item["station_name"],
        )
    )
    for rank, entry in enumerate(result, start=1):
        entry["rang"] = rank
    return result


def _worst_stations(facts):
    """Les cinq gares comptant le plus d'arrivées à 15 minutes et plus."""
    ranked = sorted(
        _by_station(facts), key=lambda s: -s["arrivees_tres_en_retard"]
    )[:5]
    return [
        {"station_name": entry["station_name"],
         "arrivees_tres_en_retard": entry["arrivees_tres_en_retard"]}
        for entry in ranked
    ]


def compute_kpis(db_path: str | Path, line: str | None = None,
                 month: int | None = None) -> dict:
    """Indicateurs du périmètre demandé, éventuellement filtré.

    ``line`` est un code de ligne (ex. ``L4``), ``month`` un numéro de
    mois présent dans les données (ex. ``5`` pour mai). Les cartes, les
    causes, la pointe/creuse et les gares portent sur le périmètre
    filtré ; la comparaison par ligne garde toutes les lignes (filtrées
    par mois), l'évolution mensuelle garde tous les mois (filtrés par
    ligne) et la comparaison semaine à semaine garde toutes les
    semaines (filtrées par ligne, un mois tronquerait les semaines à
    cheval), pour situer le périmètre dans l'ensemble. Les prévisions
    de retard portent sur les sept jours suivant les données, filtrées
    par ligne ; le mois filtré, passé, ne les concerne pas.
    """
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        facts = connection.execute(
            "SELECT f.*, d.month, d.month_label, l.line_name, "
            "s.station_name AS destination_name, s.zone AS destination_zone, "
            "c.cause_label, c.cause_family "
            "FROM fact_circulation f "
            "JOIN dim_date d ON d.date_key = f.date_key "
            "JOIN dim_line l ON l.line_code = f.line_code "
            "JOIN dim_station s ON s.station_code = f.destination_code "
            "LEFT JOIN dim_cause c ON c.cause_code = f.cause_code"
        ).fetchall()
    finally:
        connection.close()

    lines = [
        {"line_code": code,
         "line_name": next(r["line_name"] for r in facts
                           if r["line_code"] == code)}
        for code in sorted({r["line_code"] for r in facts})
    ]
    months = [
        {"month": m,
         "month_label": next(r["month_label"] for r in facts if r["month"] == m)}
        for m in sorted({r["month"] for r in facts})
    ]
    if line is not None and line not in {item["line_code"] for item in lines}:
        raise ValueError(
            f"ligne inconnue : {line} "
            f"(lignes disponibles : {', '.join(i['line_code'] for i in lines)})"
        )
    if month is not None and month not in {item["month"] for item in months}:
        raise ValueError(
            f"mois inconnu : {month} "
            f"(mois disponibles : {', '.join(str(i['month']) for i in months)})"
        )

    def filtered(rows, keep_line=True, keep_month=True):
        return [
            r for r in rows
            if (not keep_line or line is None or r["line_code"] == line)
            and (not keep_month or month is None or r["month"] == month)
        ]

    scope = filtered(facts)
    if not scope:
        raise ValueError("aucune circulation sur le périmètre demandé")

    by_line = _by_line(filtered(facts, keep_line=False))
    by_month = _by_month(filtered(facts, keep_month=False))

    # La ligne la plus fragile du semestre entier, avant / après le début
    # de sa dégradation, pour chiffrer l'insight principal.
    all_lines = _by_line(facts)
    worst = all_lines[0]
    worst_rows = [r for r in facts if r["line_code"] == worst["line_code"]]
    before = _regularity(_tuples([r for r in worst_rows if r["month"] <= 3]))
    after = _regularity(_tuples([r for r in worst_rows if r["month"] >= 4]))

    line_name = next(
        (i["line_name"] for i in lines if i["line_code"] == line), None
    )
    month_label = next(
        (i["month_label"] for i in months if i["month"] == month), None
    )
    scope_parts = []
    if line:
        scope_parts.append(f"{line} · {line_name}")
    if month:
        scope_parts.append(month_label)
    scope_label = (
        " · ".join(scope_parts) if scope_parts
        else f"Tout le réseau, {months[0]['month_label']} à {months[-1]['month_label']}"
    )

    return {
        "global": _regularity(_tuples(scope)),
        "global_reseau": _regularity(_tuples(facts)),
        "par_ligne": by_line,
        "par_mois": by_month,
        "par_semaine": _by_week(filtered(facts, keep_month=False)),
        "par_cause": _by_cause(scope),
        "pointe": _regularity(_tuples([r for r in scope if r["is_peak"]])),
        "creuse": _regularity(_tuples([r for r in scope if not r["is_peak"]])),
        "par_gare": _by_station(scope),
        "previsions": compute_forecast(facts, line=line),
        "gares_les_plus_touchees": _worst_stations(scope),
        "ligne_la_plus_fragile": {
            "line_code": worst["line_code"],
            "line_name": worst["line_name"],
            "janvier_mars": before,
            "avril_juin": after,
        },
        "filtres": {
            "ligne": line,
            "ligne_libelle": line_name,
            "mois": month,
            "mois_libelle": month_label,
            "perimetre": scope_label,
            "lignes_disponibles": lines,
            "mois_disponibles": months,
        },
    }


def main_insight(kpis: dict) -> str:
    """Phrase d'interprétation principale, entièrement chiffrée."""
    filters = kpis.get("filtres") or {}
    if filters.get("ligne") or filters.get("mois"):
        scope = kpis["global"]
        network = kpis["global_reseau"]
        gap = scope["regularite_5min_pct"] - network["regularite_5min_pct"]
        direction = "au-dessus" if gap >= 0 else "en dessous"
        text = (
            f"Sur le périmètre {filters['perimetre']}, la régularité à "
            f"5 minutes est de {scope['regularite_5min_pct']:.1f} %, soit "
            f"{abs(gap):.1f} {'point' if abs(gap) < 2 else 'points'} "
            f"{direction} du réseau entier sur le "
            f"semestre ({network['regularite_5min_pct']:.1f} %). Retard "
            f"moyen {scope['retard_moyen_min']:.1f} min, suppressions "
            f"{scope['taux_suppression_pct']:.2f} %."
        )
        if kpis["par_cause"]:
            top = kpis["par_cause"][0]
            text += (
                f" Cause dominante sur ce périmètre : "
                f"« {top['cause_label']} » avec "
                f"{top['part_minutes_pct']:.1f} % des minutes perdues."
            )
        return text
    fragile = kpis["ligne_la_plus_fragile"]
    before, after = fragile["janvier_mars"], fragile["avril_juin"]
    top_cause = kpis["par_cause"][0]
    return (
        f"La {fragile['line_name']} décroche au printemps : sa régularité à "
        f"5 minutes passe de {before['regularite_5min_pct']:.1f} % "
        f"(janvier-mars) à {after['regularite_5min_pct']:.1f} % (avril-juin), "
        f"et son taux de suppression grimpe de "
        f"{before['taux_suppression_pct']:.1f} % à "
        f"{after['taux_suppression_pct']:.1f} %. La cause dominante du réseau "
        f"est « {top_cause['cause_label']} » avec "
        f"{top_cause['part_minutes_pct']:.1f} % des minutes perdues."
    )


if __name__ == "__main__":
    from app.etl import run_pipeline

    run_pipeline()
    result = compute_kpis("donnees/pilotage_transport.db")
    print(result["global"])
    print(main_insight(result))
