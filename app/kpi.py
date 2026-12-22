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
from pathlib import Path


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


def compute_kpis(db_path: str | Path) -> dict:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        facts = connection.execute(
            "SELECT f.*, d.month, d.month_label, l.line_name, "
            "s.station_name AS destination_name, c.cause_label, c.cause_family "
            "FROM fact_circulation f "
            "JOIN dim_date d ON d.date_key = f.date_key "
            "JOIN dim_line l ON l.line_code = f.line_code "
            "JOIN dim_station s ON s.station_code = f.destination_code "
            "LEFT JOIN dim_cause c ON c.cause_code = f.cause_code"
        ).fetchall()
    finally:
        connection.close()

    def tuples(rows):
        return [(r["delay_minutes"], r["cancelled"], r["passengers"]) for r in rows]

    overall = _regularity(tuples(facts))

    by_line = []
    for code in sorted({r["line_code"] for r in facts}):
        rows = [r for r in facts if r["line_code"] == code]
        by_line.append(
            {"line_code": code, "line_name": rows[0]["line_name"], **_regularity(tuples(rows))}
        )
    by_line.sort(key=lambda item: item["regularite_5min_pct"])

    by_month = []
    for month in sorted({r["month"] for r in facts}):
        rows = [r for r in facts if r["month"] == month]
        by_month.append(
            {"month": month, "month_label": rows[0]["month_label"],
             **_regularity(tuples(rows))}
        )

    # La ligne la plus fragile, avant / après le début de sa dégradation,
    # pour chiffrer l'insight principal du semestre.
    worst = by_line[0]
    worst_rows = [r for r in facts if r["line_code"] == worst["line_code"]]
    before = _regularity(tuples([r for r in worst_rows if r["month"] <= 3]))
    after = _regularity(tuples([r for r in worst_rows if r["month"] >= 4]))

    causes = {}
    for row in facts:
        if not row["cause_label"]:
            continue
        entry = causes.setdefault(
            row["cause_label"],
            {"cause_label": row["cause_label"], "cause_family": row["cause_family"],
             "circulations_touchees": 0, "minutes_perdues": 0, "suppressions": 0},
        )
        entry["circulations_touchees"] += 1
        entry["minutes_perdues"] += row["delay_minutes"] or 0
        entry["suppressions"] += row["cancelled"]
    by_cause = sorted(causes.values(), key=lambda c: -c["minutes_perdues"])
    total_minutes = sum(c["minutes_perdues"] for c in by_cause) or 1
    for entry in by_cause:
        entry["part_minutes_pct"] = round(100 * entry["minutes_perdues"] / total_minutes, 1)

    peak = _regularity(tuples([r for r in facts if r["is_peak"]]))
    off_peak = _regularity(tuples([r for r in facts if not r["is_peak"]]))

    stations = {}
    for row in facts:
        if row["cancelled"] or (row["delay_minutes"] or 0) < 15:
            continue
        entry = stations.setdefault(
            row["destination_name"],
            {"station_name": row["destination_name"], "arrivees_tres_en_retard": 0},
        )
        entry["arrivees_tres_en_retard"] += 1
    worst_stations = sorted(
        stations.values(), key=lambda s: -s["arrivees_tres_en_retard"]
    )[:5]

    return {
        "global": overall,
        "par_ligne": by_line,
        "par_mois": by_month,
        "par_cause": by_cause,
        "pointe": peak,
        "creuse": off_peak,
        "gares_les_plus_touchees": worst_stations,
        "ligne_la_plus_fragile": {
            "line_code": worst["line_code"],
            "line_name": worst["line_name"],
            "janvier_mars": before,
            "avril_juin": after,
        },
    }


def main_insight(kpis: dict) -> str:
    """Phrase d'interprétation principale, entièrement chiffrée."""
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
