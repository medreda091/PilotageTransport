"""Générateur de données de démonstration du réseau.

Le réseau « Horizon » est entièrement fictif : six lignes, quatorze gares,
six mois de circulations simulées avec une graine fixe pour que chaque
exécution produise exactement le même jeu de données. Les retards suivent
des règles métier lisibles : heures de pointe plus fragiles, une ligne qui
se dégrade au printemps à cause de travaux d'infrastructure, des journées
météo difficiles et des suppressions plus fréquentes sur la ligne touchée.

Le fichier brut contient volontairement quelques défauts réalistes
(doublons, cause inconnue, retard négatif aberrant) pour que le pipeline
ETL ait un vrai travail de contrôle qualité à faire.
"""

from __future__ import annotations

import csv
import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

SEED = 20261222
START_DATE = date(2026, 1, 1)
END_DATE = date(2026, 6, 30)

# La ligne des Cimes se dégrade à partir d'avril : c'est le fil rouge
# métier du jeu de données, celui que les KPI doivent faire ressortir.
DEGRADED_LINE = "L4"
DEGRADATION_START = date(2026, 4, 1)


@dataclass(frozen=True)
class Station:
    code: str
    name: str
    zone: str


@dataclass(frozen=True)
class Line:
    code: str
    name: str
    origin: str
    destination: str
    trains_per_weekday: int
    base_passengers: int
    fragility: float  # multiplicateur de retard propre à la ligne


STATIONS = [
    Station("VAL", "Valmont Centre", "Centre"),
    Station("POR", "Port-Neuf", "Littoral"),
    Station("AUB", "Aubenas-les-Pins", "Sud"),
    Station("CIM", "Cimes Hautes", "Montagne"),
    Station("RIV", "Rivière-Claire", "Est"),
    Station("PLA", "Plaine du Soleil", "Sud"),
    Station("FOR", "Forêt-Noire", "Nord"),
    Station("LAC", "Lac Bleu", "Est"),
    Station("COL", "Col Saint-Martin", "Montagne"),
    Station("GAR", "Gare du Levant", "Centre"),
    Station("OUE", "Ouest Industriel", "Ouest"),
    Station("MAR", "Marais Salants", "Littoral"),
    Station("UNI", "Université", "Centre"),
    Station("AER", "Aéroport Régional", "Ouest"),
]

LINES = [
    Line("L1", "Ligne du Littoral", "VAL", "POR", 34, 420, 0.85),
    Line("L2", "Ligne du Sud", "VAL", "PLA", 30, 380, 0.95),
    Line("L3", "Ligne de l'Est", "GAR", "LAC", 28, 310, 1.0),
    Line("L4", "Ligne des Cimes", "VAL", "CIM", 22, 240, 1.15),
    Line("L5", "Ligne du Nord", "GAR", "FOR", 24, 260, 1.05),
    Line("L6", "Ligne de l'Ouest", "UNI", "AER", 26, 350, 0.9),
]

# Causes de retard : code, libellé, famille, poids de base.
CAUSES = [
    ("INFRA", "Travaux et limitation d'infrastructure", "Infrastructure", 18),
    ("MATERIEL", "Panne ou indisponibilité du matériel", "Matériel", 16),
    ("CIRCULATION", "Régulation du trafic et conflits de circulation", "Exploitation", 22),
    ("VOYAGEURS", "Affluence et temps d'échange en gare", "Exploitation", 15),
    ("METEO", "Conditions météo dégradées", "Externe", 10),
    ("PERSONNEL", "Indisponibilité du personnel de conduite", "Exploitation", 8),
    ("EXTERNE", "Incident externe sur les voies", "Externe", 11),
]


def _is_peak(moment: datetime) -> bool:
    return moment.hour in (7, 8, 17, 18)


def _pick_cause(rng: random.Random, line: Line, day: date, bad_weather: bool) -> str:
    weights = []
    for code, _label, _family, weight in CAUSES:
        adjusted = weight
        if code == "INFRA" and line.code == DEGRADED_LINE and day >= DEGRADATION_START:
            adjusted *= 4.5  # les travaux sur la ligne des Cimes dominent le printemps
        if code == "METEO" and bad_weather:
            adjusted *= 5
        weights.append(adjusted)
    return rng.choices([c[0] for c in CAUSES], weights=weights, k=1)[0]


def _draw_delay(rng: random.Random, line: Line, departure: datetime, bad_weather: bool) -> int:
    """Retard à l'arrivée en minutes, toujours positif ou nul dans le brut sain."""
    fragility = line.fragility
    if line.code == DEGRADED_LINE and departure.date() >= DEGRADATION_START:
        fragility *= 2.6
    if _is_peak(departure):
        fragility *= 1.45
    if bad_weather:
        fragility *= 1.8

    roll = rng.random()
    if roll < 0.62:
        delay = rng.choice([0, 0, 1, 1, 2])
    elif roll < 0.85:
        delay = rng.randint(3, 7)
    elif roll < 0.96:
        delay = rng.randint(8, 18)
    else:
        delay = rng.randint(19, 55)
    # Plafond réaliste : au-delà de deux heures et demie, la circulation
    # serait supprimée plutôt qu'assurée avec un tel retard.
    return min(150, max(0, round(delay * fragility)))


def generate_rows(seed: int = SEED) -> list[dict]:
    """Produit les circulations brutes, défauts de qualité inclus."""
    rng = random.Random(seed)
    rows: list[dict] = []
    counter = 0
    day = START_DATE
    while day <= END_DATE:
        # Environ une journée sur douze est météo-difficile sur tout le réseau.
        bad_weather = rng.random() < 0.08
        weekday = day.weekday()
        for line in LINES:
            trains = line.trains_per_weekday
            if weekday >= 5:
                trains = max(10, round(trains * 0.62))
            for index in range(trains):
                counter += 1
                # Départs étalés de 5 h 30 à 23 h, densifiés aux pointes.
                minute_of_day = 330 + int((index + rng.random()) * (1050 / trains))
                planned = datetime.combine(day, time()) + timedelta(minutes=minute_of_day)
                duration = rng.randint(38, 95)
                planned_arrival = planned + timedelta(minutes=duration)

                suppression_rate = 0.016
                if line.code == DEGRADED_LINE and day >= DEGRADATION_START:
                    suppression_rate = 0.055
                if bad_weather:
                    suppression_rate *= 1.7
                cancelled = rng.random() < suppression_rate

                delay = 0 if cancelled else _draw_delay(rng, line, planned, bad_weather)
                cause = ""
                if cancelled or delay >= 5:
                    cause = _pick_cause(rng, line, day, bad_weather)

                passengers = int(
                    line.base_passengers
                    * (1.55 if _is_peak(planned) else 0.72)
                    * (0.55 if weekday >= 5 else 1.0)
                    * rng.uniform(0.75, 1.25)
                )
                if cancelled:
                    passengers = 0

                rows.append(
                    {
                        "circulation_id": f"CIRC-{counter:06d}",
                        "date": day.isoformat(),
                        "line_code": line.code,
                        "origin_code": line.origin,
                        "destination_code": line.destination,
                        "planned_departure": planned.isoformat(timespec="minutes"),
                        "planned_arrival": planned_arrival.isoformat(timespec="minutes"),
                        "actual_arrival": ""
                        if cancelled
                        else (planned_arrival + timedelta(minutes=delay)).isoformat(
                            timespec="minutes"
                        ),
                        "delay_minutes": "" if cancelled else delay,
                        "cancelled": 1 if cancelled else 0,
                        "cause_code": cause,
                        "passengers": passengers,
                        "peak": 1 if _is_peak(planned) else 0,
                    }
                )
        day += timedelta(days=1)

    _inject_defects(rows, rng)
    return rows


def _inject_defects(rows: list[dict], rng: random.Random) -> None:
    """Ajoute les défauts que le contrôle qualité de l'ETL doit attraper."""
    # Doublons exacts de quelques circulations.
    for _ in range(14):
        rows.append(dict(rng.choice(rows)))
    # Causes inconnues du référentiel.
    for row in rng.sample(rows, 9):
        if row["cause_code"]:
            row["cause_code"] = "INCONNUE_X"
    # Retards négatifs aberrants (erreur de saisie côté exploitation).
    candidates = [r for r in rows if r["delay_minutes"] not in ("", 0)]
    for row in rng.sample(candidates, 7):
        row["delay_minutes"] = -rng.randint(20, 90)
    # Fréquentation manquante.
    for row in rng.sample(rows, 11):
        row["passengers"] = ""


def station_rows() -> list[dict]:
    return [
        {"station_code": s.code, "station_name": s.name, "zone": s.zone} for s in STATIONS
    ]


def line_rows() -> list[dict]:
    names = {s.code: s.name for s in STATIONS}
    return [
        {
            "line_code": line.code,
            "line_name": line.name,
            "origin_code": line.origin,
            "origin_name": names[line.origin],
            "destination_code": line.destination,
            "destination_name": names[line.destination],
        }
        for line in LINES
    ]


def cause_rows() -> list[dict]:
    return [
        {"cause_code": code, "cause_label": label, "cause_family": family}
        for code, label, family, _weight in CAUSES
    ]


def write_raw_csvs(directory: str | Path, seed: int = SEED) -> dict[str, int]:
    """Écrit les fichiers bruts et retourne le nombre de lignes par fichier."""
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    datasets = {
        "circulations_brutes.csv": generate_rows(seed),
        "gares.csv": station_rows(),
        "lignes.csv": line_rows(),
        "causes.csv": cause_rows(),
    }
    counts = {}
    for filename, rows in datasets.items():
        with (target / filename).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        counts[filename] = len(rows)
    return counts


if __name__ == "__main__":
    for name, count in write_raw_csvs("donnees/brutes").items():
        print(f"{name} : {count} lignes")
