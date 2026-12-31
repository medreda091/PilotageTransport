"""Prévisions simples du retard moyen, par ligne et par tranche horaire.

Méthode volontairement lisible, sans boîte noire, en trois composantes
multiplicatives calculées sur les circulations assurées (les
suppressions ne sont pas prévues, elles restent suivies à part) :

1. **Niveau récent** : moyenne mobile du retard moyen de la ligne sur
   les 28 derniers jours d'historique. C'est elle qui capte un
   décrochage en cours, comme celui de la Ligne des Cimes au printemps,
   là où une moyenne de semestre le diluerait.
2. **Saisonnalité horaire** : indice de tranche par ligne, rapport du
   retard moyen de la tranche à celui de la ligne sur les 12 dernières
   semaines (84 jours). Les pointes du matin et du soir ressortent
   au-dessus de 1, la journée en dessous.
3. **Saisonnalité hebdomadaire** : indice du jour de semaine calculé
   sur tout le réseau sur 12 semaines, atténué de moitié vers 1 :
   l'effet jour est faible dans les données, l'atténuation évite de
   surajuster du bruit.

Prévision d'une cellule (ligne, tranche, jour) =
niveau récent × indice de tranche × indice du jour.

La méthode est validée en rétro-test : on la rejoue telle quelle à
14 jours de la fin des données et on compare ses prévisions par
ligne × tranche au retard moyen réellement observé, contre un naïf
« moyenne de semestre par ligne et tranche ». L'erreur moyenne
absolue du rétro-test, par ligne, donne la fourchette indicative
affichée autour de chaque prévision — ce n'est pas un intervalle de
confiance, et la prévision porte sur un retard moyen de cellule,
jamais sur une circulation précise.

En ligne de commande :

    python3 -m app.forecast
    python3 -m app.forecast --ligne L4
    python3 -m app.forecast --horizon 14
"""

from __future__ import annotations

import argparse
import sqlite3
import statistics
from datetime import date, timedelta
from pathlib import Path

DEFAULT_DB = "donnees/pilotage_transport.db"

LEVEL_DAYS = 28
SEASON_DAYS = 84
BACKTEST_DAYS = 14
WEEKDAY_SHRINK = 0.5

# Tranches horaires sur l'heure de départ prévu. Les bornes reprennent
# les pointes du projet (7 h-9 h et 17 h-19 h, cf. is_peak).
TIME_SLOTS = [
    ("debut_service", "Début de service (5 h-7 h)", 5, 7),
    ("pointe_matin", "Pointe du matin (7 h-9 h)", 7, 9),
    ("journee", "Journée (9 h-17 h)", 9, 17),
    ("pointe_soir", "Pointe du soir (17 h-19 h)", 17, 19),
    ("soiree", "Soirée (19 h-23 h)", 19, 23),
]
SLOT_LABELS = {code: label for code, label, _start, _end in TIME_SLOTS}
WEEKDAY_LABELS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi",
                  "samedi", "dimanche"]


def slot_for_hour(hour: int) -> str:
    """Tranche horaire d'une heure de départ prévu."""
    for code, _label, start, end in TIME_SLOTS:
        if start <= hour < end:
            return code
    # Hors des bornes du service simulé (avant 5 h, à partir de 23 h) :
    # rattaché à la tranche de bord la plus proche plutôt que perdu.
    return TIME_SLOTS[0][0] if hour < TIME_SLOTS[0][2] else TIME_SLOTS[-1][0]


def _assured_rows(facts) -> list[tuple]:
    """(jour, ligne, tranche, retard) des circulations assurées."""
    rows = []
    for row in facts:
        if row["cancelled"] or row["delay_minutes"] is None:
            continue
        rows.append((
            date.fromisoformat(row["date_key"]),
            row["line_code"],
            slot_for_hour(int(row["planned_departure"][11:13])),
            row["delay_minutes"],
        ))
    return rows


def _mean(values: list[int]) -> float:
    return statistics.fmean(values) if values else 0.0


def _components(rows: list[tuple], cutoff: date) -> dict:
    """Niveau, indices de tranche et de jour, avant ``cutoff``.

    ``rows`` ne doit contenir que de l'historique antérieur à
    ``cutoff`` : c'est ce qui rend le rétro-test honnête, la méthode
    rejouée à une date passée ne voit pas la suite.
    """
    level_start = cutoff - timedelta(days=LEVEL_DAYS)
    season_start = cutoff - timedelta(days=SEASON_DAYS)
    level_delays: dict[str, list[int]] = {}
    season_line: dict[str, list[int]] = {}
    season_slot: dict[tuple, list[int]] = {}
    season_weekday: dict[int, list[int]] = {}
    season_all: list[int] = []
    for day, line, slot, delay in rows:
        if day >= level_start:
            level_delays.setdefault(line, []).append(delay)
        if day >= season_start:
            season_line.setdefault(line, []).append(delay)
            season_slot.setdefault((line, slot), []).append(delay)
            season_weekday.setdefault(day.weekday(), []).append(delay)
            season_all.append(delay)
    if not season_all or not level_delays:
        raise ValueError(
            "historique insuffisant pour prévoir "
            f"(besoin de {LEVEL_DAYS} jours avant le {cutoff.isoformat()})"
        )

    network_season_mean = _mean(season_all)
    weekday_index = {}
    for weekday in range(7):
        raw = (_mean(season_weekday.get(weekday, [])) / network_season_mean
               if network_season_mean else 1.0)
        weekday_index[weekday] = 1 + WEEKDAY_SHRINK * (raw - 1)

    lines = {}
    for line in sorted(level_delays):
        season_mean = _mean(season_line.get(line, []))
        slot_index = {}
        slot_counts = {}
        for code, _label, _start, _end in TIME_SLOTS:
            delays = season_slot.get((line, code), [])
            slot_counts[code] = len(delays)
            slot_index[code] = (
                _mean(delays) / season_mean
                if delays and season_mean else 1.0
            )
        lines[line] = {
            "niveau_recent_min": _mean(level_delays[line]),
            "circulations_niveau": len(level_delays[line]),
            "indice_tranche": slot_index,
            "circulations_saison_tranche": slot_counts,
        }
    return {"lignes": lines, "indice_jour": weekday_index}


def _predict(components: dict, line: str, slot: str, weekday: int) -> float:
    line_components = components["lignes"][line]
    return (
        line_components["niveau_recent_min"]
        * line_components["indice_tranche"][slot]
        * components["indice_jour"][weekday]
    )


def _backtest(rows: list[tuple], horizon_start: date,
              lines: list[str]) -> dict:
    """Rétro-test sur les 14 derniers jours avant l'horizon.

    La méthode est rejouée à la date de coupure, sans voir la période
    testée ; l'erreur est mesurée par cellule ligne × tranche sur le
    retard moyen observé, pondérée par les circulations, et comparée
    au naïf « moyenne de tout l'historique avant coupure ».
    """
    cutoff = horizon_start - timedelta(days=BACKTEST_DAYS)
    history = [row for row in rows if row[0] < cutoff]
    test = [row for row in rows if cutoff <= row[0] < horizon_start]
    components = _components(history, cutoff)

    naive_delays: dict[tuple, list[int]] = {}
    for _day, line, slot, delay in history:
        naive_delays.setdefault((line, slot), []).append(delay)

    weighted_error = 0.0
    weighted_naive = 0.0
    total = 0
    cells = 0
    error_by_line: dict[str, list] = {}
    for line in lines:
        for code, _label, _start, _end in TIME_SLOTS:
            cell = [row for row in test if row[1] == line and row[2] == code]
            if not cell:
                continue
            actual = _mean([row[3] for row in cell])
            predicted = _mean([
                _predict(components, line, code, row[0].weekday())
                for row in cell
            ])
            naive = _mean(naive_delays.get((line, code), []))
            weighted_error += abs(predicted - actual) * len(cell)
            weighted_naive += abs(naive - actual) * len(cell)
            total += len(cell)
            cells += 1
            line_error = error_by_line.setdefault(line, [0.0, 0])
            line_error[0] += abs(predicted - actual) * len(cell)
            line_error[1] += len(cell)

    mae = weighted_error / total if total else 0.0
    naive_mae = weighted_naive / total if total else 0.0
    return {
        "debut_test": cutoff.isoformat(),
        "fin_test": (horizon_start - timedelta(days=1)).isoformat(),
        "jours_testes": BACKTEST_DAYS,
        "cellules": cells,
        "circulations_testees": total,
        "erreur_moyenne_absolue_min": round(mae, 2),
        "erreur_naif_historique_min": round(naive_mae, 2),
        "amelioration_vs_naif_pct": round(
            100 * (naive_mae - mae) / naive_mae, 1
        ) if naive_mae else 0.0,
        "erreur_par_ligne_min": {
            line: round(error / count, 2) if count else 0.0
            for line, (error, count) in sorted(error_by_line.items())
        },
    }


def compute_forecast(facts, line: str | None = None,
                     horizon_days: int = 7) -> dict:
    """Prévisions du retard moyen sur les jours suivant les données.

    ``facts`` : lignes du modèle en étoile (mappings avec date_key,
    line_code, line_name, planned_departure, delay_minutes,
    cancelled). ``line`` restreint la sortie à une ligne ; l'indice
    du jour de semaine reste calculé sur tout le réseau.
    """
    if not 1 <= horizon_days <= 31:
        raise ValueError("horizon doit être entre 1 et 31 jours")
    facts = list(facts)
    if not facts:
        raise ValueError("aucune circulation pour prévoir")
    line_names = {}
    for row in facts:
        line_names[row["line_code"]] = row["line_name"]
    if line is not None and line not in line_names:
        raise ValueError(
            f"ligne inconnue : {line} "
            f"(lignes disponibles : {', '.join(sorted(line_names))})"
        )
    reference = max(date.fromisoformat(row["date_key"]) for row in facts)
    horizon_start = reference + timedelta(days=1)
    horizon_dates = [horizon_start + timedelta(days=offset)
                     for offset in range(horizon_days)]

    rows = _assured_rows(facts)
    components = _components(rows, horizon_start)
    selected = [line] if line else sorted(line_names)
    validation = _backtest(rows, horizon_start, selected)

    daily = []
    for day in horizon_dates:
        for code in selected:
            for slot, label, _start, _end in TIME_SLOTS:
                daily.append({
                    "date": day.isoformat(),
                    "jour_semaine": WEEKDAY_LABELS[day.weekday()],
                    "line_code": code,
                    "line_name": line_names[code],
                    "tranche_code": slot,
                    "tranche_label": label,
                    "retard_moyen_prevu_min": round(
                        _predict(components, code, slot, day.weekday()), 1
                    ),
                    "indice_jour": round(
                        components["indice_jour"][day.weekday()], 3
                    ),
                })

    cells = []
    for code in selected:
        line_components = components["lignes"][code]
        line_error = validation["erreur_par_ligne_min"].get(
            code, validation["erreur_moyenne_absolue_min"]
        )
        for slot, label, _start, _end in TIME_SLOTS:
            predicted = _mean([
                _predict(components, code, slot, day.weekday())
                for day in horizon_dates
            ])
            cells.append({
                "line_code": code,
                "line_name": line_names[code],
                "tranche_code": slot,
                "tranche_label": label,
                "niveau_recent_min": round(
                    line_components["niveau_recent_min"], 1
                ),
                "indice_tranche": round(
                    line_components["indice_tranche"][slot], 2
                ),
                "retard_moyen_prevu_min": round(predicted, 1),
                "fourchette_basse_min": round(
                    max(0.0, predicted - line_error), 1
                ),
                "fourchette_haute_min": round(predicted + line_error, 1),
                "circulations_saison": (
                    line_components["circulations_saison_tranche"][slot]
                ),
            })
    cells.sort(key=lambda cell: -cell["retard_moyen_prevu_min"])
    for rank, cell in enumerate(cells, start=1):
        cell["rang"] = rank

    # Moyenne prévue du périmètre, pondérée par les volumes récents de
    # chaque cellule (saison de 12 semaines) : une tranche de journée
    # pèse plus qu'un début de service.
    total_weight = sum(cell["circulations_saison"] for cell in cells)
    weighted_forecast = (
        sum(cell["retard_moyen_prevu_min"] * cell["circulations_saison"]
            for cell in cells) / total_weight
        if total_weight else 0.0
    )

    return {
        "date_reference": reference.isoformat(),
        "horizon": {
            "debut": horizon_dates[0].isoformat(),
            "fin": horizon_dates[-1].isoformat(),
            "jours": horizon_days,
        },
        "methode": {
            "niveau": (
                f"moyenne mobile du retard moyen de la ligne sur "
                f"{LEVEL_DAYS} jours"
            ),
            "saisonnalite_horaire": (
                f"indice de tranche par ligne sur {SEASON_DAYS} jours"
            ),
            "saisonnalite_hebdomadaire": (
                f"indice du jour de semaine sur tout le réseau, "
                f"atténué de moitié vers 1"
            ),
            "formule": "niveau récent × indice de tranche × indice du jour",
        },
        "synthese": {
            "retard_moyen_prevu_min": round(weighted_forecast, 1),
            "cellule_la_plus_a_risque": cells[0] if cells else None,
        },
        "par_ligne_tranche": cells,
        "previsions_journalieres": daily,
        "validation": validation,
    }


def delay_forecast(db_path: str | Path, line: str | None = None,
                   horizon_days: int = 7) -> dict:
    """Prévisions depuis la base SQLite, avec libellé de périmètre."""
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        facts = connection.execute(
            "SELECT f.date_key, f.line_code, f.planned_departure, "
            "f.delay_minutes, f.cancelled, l.line_name "
            "FROM fact_circulation f "
            "JOIN dim_line l ON l.line_code = f.line_code"
        ).fetchall()
    finally:
        connection.close()
    forecast = compute_forecast(facts, line=line, horizon_days=horizon_days)
    if line:
        line_name = next(
            cell["line_name"] for cell in forecast["par_ligne_tranche"]
        )
        forecast["perimetre"] = f"{line} · {line_name}"
    else:
        forecast["perimetre"] = "Tout le réseau"
    return forecast


def _fmt(value: float, digits: int = 1) -> str:
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def format_forecast(forecast: dict) -> str:
    """Prévisions en texte : matrice ligne × tranche et validation."""
    horizon = forecast["horizon"]
    validation = forecast["validation"]
    riskiest = forecast["synthese"]["cellule_la_plus_a_risque"]
    lines = [
        f"Prévisions de retard du {horizon['debut']} au {horizon['fin']} "
        f"({horizon['jours']} jours) — {forecast['perimetre']}",
        f"Données jusqu'au {forecast['date_reference']} · "
        f"{forecast['methode']['formule']}",
        f"Retard moyen prévu du périmètre : "
        f"{_fmt(forecast['synthese']['retard_moyen_prevu_min'])} min",
        "",
    ]
    cells = {
        (cell["line_code"], cell["tranche_code"]): cell
        for cell in forecast["par_ligne_tranche"]
    }
    line_codes = sorted(
        {cell["line_code"] for cell in forecast["par_ligne_tranche"]},
        key=lambda code: -next(
            cell["niveau_recent_min"]
            for cell in forecast["par_ligne_tranche"]
            if cell["line_code"] == code
        ),
    )
    header = "Ligne".ljust(28) + "".join(
        label.split(" (")[0].rjust(16)
        for _code, label, _start, _end in TIME_SLOTS
    )
    lines.append(header)
    for code in line_codes:
        name = cells[(code, TIME_SLOTS[0][0])]["line_name"]
        row = f"{code} · {name}".ljust(28)
        for slot, _label, _start, _end in TIME_SLOTS:
            value = cells[(code, slot)]["retard_moyen_prevu_min"]
            row += f"{_fmt(value)} min".rjust(16)
        lines.append(row)
    lines += [
        "",
        f"Lecture : la cellule la plus à risque est "
        f"{riskiest['line_code']} · {riskiest['line_name']} en "
        f"{riskiest['tranche_label'].lower()} : "
        f"{_fmt(riskiest['retard_moyen_prevu_min'])} min de retard moyen "
        f"prévu (fourchette indicative "
        f"{_fmt(riskiest['fourchette_basse_min'])}-"
        f"{_fmt(riskiest['fourchette_haute_min'])} min, niveau récent "
        f"{_fmt(riskiest['niveau_recent_min'])} min, indice de tranche "
        f"{_fmt(riskiest['indice_tranche'], 2)}).",
        f"Validation en rétro-test du {validation['debut_test']} au "
        f"{validation['fin_test']} ({validation['cellules']} cellules "
        f"ligne × tranche) : erreur moyenne absolue "
        f"{_fmt(validation['erreur_moyenne_absolue_min'], 2)} min, "
        f"contre {_fmt(validation['erreur_naif_historique_min'], 2)} min "
        f"pour la moyenne d'historique "
        f"({_fmt(validation['amelioration_vs_naif_pct'])} % de mieux). "
        f"Prévision d'un retard moyen de cellule, pas d'une circulation ; "
        f"les suppressions ne sont pas prévues.",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Prévisions du retard moyen par ligne et tranche horaire"
    )
    parser.add_argument("--ligne", help="code de ligne (ex. L4)")
    parser.add_argument("--horizon", type=int, default=7,
                        help="nombre de jours à prévoir (défaut 7)")
    parser.add_argument("--base", default=DEFAULT_DB,
                        help="chemin de la base SQLite")
    args = parser.parse_args(argv)
    try:
        forecast = delay_forecast(
            args.base,
            line=args.ligne.strip().upper() if args.ligne else None,
            horizon_days=args.horizon,
        )
    except ValueError as error:
        parser.error(str(error))
    print(format_forecast(forecast))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
