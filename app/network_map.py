"""Carte schématique du réseau Horizon, coloriée par état des lignes.

Le plan est schématique, pas géographique : les positions sont choisies
pour lire les six lignes et leurs correspondances d'un coup d'œil, comme
un plan de métro. Chaque ligne est coloriée selon sa régularité à
5 minutes, avec exactement les seuils des alertes (app.alerts) :
fluide à 60 % et plus, vigilance entre 50 et 60 %, critique sous 50 %.
Une ligne sans circulation assurée sur le périmètre reste en gris
« sans données » plutôt que d'afficher un 0 % trompeur.

La même carte sert à deux lectures, avec les mêmes définitions :
- l'état du flux simulé à l'heure choisie (``/carte.svg`` et
  ``/flux/carte`` dans l'API, ligne de commande ci-dessous) ;
- la régularité du semestre ou du mois filtré, dans le tableau de bord.

Les gares intermédiaires du plan situent les lignes les unes par
rapport aux autres ; les circulations simulées restent décrites de gare
d'origine à gare de destination dans le modèle en étoile. Réseau
entièrement fictif, données de démonstration simulées.
"""

from __future__ import annotations

import argparse
import html
from pathlib import Path

from app.generator import LINES, STATIONS
from app.realtime import DEFAULT_CLOCK, snapshot

# Seuils partagés avec les alertes de régularité : une ligne en
# vigilance ou en critique sur la carte est la même que celle qui
# déclenche une alerte sur la fenêtre glissante.
WATCH_THRESHOLD = 60.0
CRITICAL_THRESHOLD = 50.0

STATUS_COLORS = {
    "fluide": "#0f766e",
    "vigilance": "#d97706",
    "critique": "#b91c1c",
    "sans données": "#9ca3af",
}
INK = "#1f2937"
MUTED = "#6b7280"

# Positions schématiques des gares (x, y) et décalage du libellé
# (dx, dy, ancrage), dans un repère de 1000 × 640.
STATION_LAYOUT = {
    "POR": (90, 190, 0, -18, "middle"),
    "MAR": (215, 300, -14, 5, "end"),
    "VAL": (375, 330, 0, -20, "middle"),
    "GAR": (545, 330, 0, -20, "middle"),
    "RIV": (705, 330, 0, -20, "middle"),
    "LAC": (880, 330, 0, -20, "middle"),
    "FOR": (545, 125, 0, -18, "middle"),
    "COL": (705, 195, 0, -20, "middle"),
    "CIM": (880, 110, 0, -18, "middle"),
    "UNI": (375, 475, 0, 32, "middle"),
    "OUE": (230, 475, 0, 32, "middle"),
    "AER": (90, 475, 0, 32, "middle"),
    "AUB": (545, 535, 0, 32, "middle"),
    "PLA": (740, 535, 0, 32, "middle"),
}

# Desserte schématique de chaque ligne, de l'origine à la destination
# du référentiel. Les gares partagées sont les correspondances :
# Valmont Centre (L1, L2, L4), Gare du Levant (L3, L4, L5) et
# Université (L2, L6).
LINE_PATHS = {
    "L1": ("VAL", "MAR", "POR"),
    "L2": ("VAL", "UNI", "AUB", "PLA"),
    "L3": ("GAR", "RIV", "LAC"),
    "L4": ("VAL", "GAR", "COL", "CIM"),
    "L5": ("GAR", "FOR"),
    "L6": ("UNI", "OUE", "AER"),
}

# Position du badge « code · régularité » de chaque ligne, posée à côté
# du tracé pour ne pas masquer les gares.
BADGE_POSITIONS = {
    "L1": (140, 232),
    "L2": (455, 482),
    "L3": (792, 300),
    "L4": (625, 232),
    "L5": (582, 228),
    "L6": (230, 440),
}

_STATION_NAMES = {station.code: station.name for station in STATIONS}
_LINE_NAMES = {line.code: line.name for line in LINES}


def interchange_stations() -> set[str]:
    """Gares desservies par au moins deux lignes du plan."""
    counts: dict[str, int] = {}
    for path in LINE_PATHS.values():
        for code in path:
            counts[code] = counts.get(code, 0) + 1
    return {code for code, count in counts.items() if count > 1}


def status_for(regularity_pct: float, assured: int) -> str:
    """État d'une ligne selon sa régularité à 5 minutes.

    Sans circulation assurée, la régularité n'est pas définie : l'état
    est « sans données », jamais « critique » sur un 0 % de convention.
    """
    if assured <= 0:
        return "sans données"
    if regularity_pct < CRITICAL_THRESHOLD:
        return "critique"
    if regularity_pct < WATCH_THRESHOLD:
        return "vigilance"
    return "fluide"


def build_map_state(line_rows: list[dict]) -> list[dict]:
    """État des six lignes du plan, depuis des lignes de KPI par ligne.

    ``line_rows`` vient indifféremment de l'historique (app.kpi) ou du
    flux simulé (app.realtime) : mêmes champs, mêmes définitions. Une
    ligne absente du périmètre est « sans données ».
    """
    rows = {row["line_code"]: row for row in line_rows}
    state = []
    for line in LINES:
        row = rows.get(line.code)
        circulations = row["circulations"] if row else 0
        cancellations = row["suppressions"] if row else 0
        assured = circulations - cancellations
        regularity = row["regularite_5min_pct"] if row else None
        status = status_for(regularity or 0.0, assured)
        state.append(
            {
                "ligne": line.code,
                "ligne_libelle": _LINE_NAMES[line.code],
                "etat": status,
                "couleur": STATUS_COLORS[status],
                "regularite_5min_pct": regularity if assured > 0 else None,
                "circulations": circulations,
                "suppressions": cancellations,
                "retard_moyen_min": row["retard_moyen_min"] if row else None,
                "gares": [
                    {"code": code, "nom": _STATION_NAMES[code]}
                    for code in LINE_PATHS[line.code]
                ],
            }
        )
    return state


def _fr(value: float, digits: int = 1) -> str:
    """Nombre au format français (virgule décimale)."""
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def render_network_map(
    line_rows: list[dict],
    title: str = "Carte du réseau Horizon",
    subtitle: str = "",
) -> str:
    """SVG autonome du plan, colorié par état des lignes."""
    state = {entry["ligne"]: entry for entry in build_map_state(line_rows)}
    interchanges = interchange_stations()
    parts = [
        '<svg viewBox="0 0 1000 640" role="img" '
        f'aria-label="{html.escape(title)}" '
        'style="width:100%;height:auto" '
        'xmlns="http://www.w3.org/2000/svg">',
        f"<title>{html.escape(title)}</title>",
        '<rect x="0" y="0" width="1000" height="640" fill="#fbfdfd"/>',
        f'<text x="36" y="48" font-size="24" font-weight="700" '
        f'fill="{INK}">{html.escape(title)}</text>',
    ]
    if subtitle:
        parts.append(
            f'<text x="36" y="76" font-size="15" fill="{MUTED}">'
            f"{html.escape(subtitle)}</text>"
        )

    # Tracés des lignes, sous les gares.
    for code, path in LINE_PATHS.items():
        entry = state[code]
        points = " ".join(
            f"{STATION_LAYOUT[station][0]},{STATION_LAYOUT[station][1]}"
            for station in path
        )
        width = 11 if entry["etat"] == "critique" else 8
        parts.append(
            f'<polyline points="{points}" fill="none" '
            f'stroke="{entry["couleur"]}" stroke-width="{width}" '
            f'stroke-linejoin="round" stroke-linecap="round">'
            f"<title>{code} · {html.escape(entry['ligne_libelle'])} : "
            f"{html.escape(entry['etat'])}"
            + (
                f", régularité à 5 minutes "
                f"{_fr(entry['regularite_5min_pct'])} %"
                if entry["regularite_5min_pct"] is not None
                else ""
            )
            + "</title></polyline>"
        )

    # Gares : anneau double pour les correspondances.
    for code, (x, y, dx, dy, anchor) in STATION_LAYOUT.items():
        if code in interchanges:
            parts.append(
                f'<circle cx="{x}" cy="{y}" r="13" fill="#ffffff" '
                f'stroke="{INK}" stroke-width="3"/>'
                f'<circle cx="{x}" cy="{y}" r="5" fill="{INK}"/>'
            )
        else:
            parts.append(
                f'<circle cx="{x}" cy="{y}" r="8" fill="#ffffff" '
                f'stroke="{INK}" stroke-width="3"/>'
            )
        weight = ' font-weight="700"' if code in interchanges else ""
        parts.append(
            f'<text x="{x + dx}" y="{y + dy}" text-anchor="{anchor}" '
            f'font-size="15"{weight} fill="{INK}">'
            f"{html.escape(_STATION_NAMES[code])}</text>"
        )

    # Badges code + régularité, dans la couleur de l'état.
    for code, (x, y) in BADGE_POSITIONS.items():
        entry = state[code]
        label = code
        if entry["regularite_5min_pct"] is not None:
            label += f" · {_fr(entry['regularite_5min_pct'])} %"
        else:
            label += " · —"
        badge_width = 24 + 8 * len(label)
        parts.append(
            f'<rect x="{x - badge_width // 2}" y="{y - 16}" '
            f'width="{badge_width}" height="26" rx="13" '
            f'fill="{entry["couleur"]}"/>'
            f'<text x="{x}" y="{y + 2}" text-anchor="middle" '
            f'font-size="14" font-weight="700" fill="#ffffff">'
            f"{html.escape(label)}</text>"
        )

    # Légende des états, mêmes seuils que les alertes.
    legend = [
        ("fluide", "Fluide (≥ 60 %)"),
        ("vigilance", "Vigilance (50 à 60 %)"),
        ("critique", "Critique (< 50 %)"),
        ("sans données", "Sans données"),
    ]
    x = 36
    for status, label in legend:
        parts.append(
            f'<rect x="{x}" y="596" width="30" height="9" rx="4" '
            f'fill="{STATUS_COLORS[status]}"/>'
            f'<text x="{x + 38}" y="606" font-size="14" fill="{INK}">'
            f"{html.escape(label)}</text>"
        )
        x += 42 + 8 * len(label) + 28
    parts.append(
        f'<text x="964" y="48" text-anchor="end" font-size="13" '
        f'fill="{MUTED}">Plan schématique, réseau fictif</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


def network_map_snapshot(
    db_path: str | Path,
    day: str | None = None,
    clock: str = DEFAULT_CLOCK,
) -> dict:
    """État des lignes du plan à l'heure simulée du flux."""
    live = snapshot(db_path, day, clock, last_events=0)
    state = build_map_state(live["par_ligne"])
    counts = {status: 0 for status in STATUS_COLORS}
    for entry in state:
        counts[entry["etat"]] += 1
    measured = [e for e in state if e["regularite_5min_pct"] is not None]
    fragile = (
        min(measured, key=lambda e: e["regularite_5min_pct"])
        if measured
        else None
    )
    return {
        "jour": live["jour"],
        "heure_simulee": live["heure_simulee"],
        "evenements_recus": live["evenements_recus"],
        "lignes": state,
        "synthese": {
            "fluides": counts["fluide"],
            "vigilance": counts["vigilance"],
            "critiques": counts["critique"],
            "sans_donnees": counts["sans données"],
        },
        "ligne_la_plus_fragile": (
            {
                "ligne": fragile["ligne"],
                "ligne_libelle": fragile["ligne_libelle"],
                "regularite_5min_pct": fragile["regularite_5min_pct"],
                "etat": fragile["etat"],
            }
            if fragile
            else None
        ),
    }


def live_map_svg(
    db_path: str | Path,
    day: str | None = None,
    clock: str = DEFAULT_CLOCK,
) -> str:
    """Carte SVG de l'état du flux à l'heure simulée."""
    live = snapshot(db_path, day, clock, last_events=0)
    return render_network_map(
        live["par_ligne"],
        title="Carte du réseau Horizon — état du flux simulé",
        subtitle=(
            f"Le {live['jour']} à {live['heure_simulee']} (heure simulée) · "
            f"{live['evenements_recus']} événements reçus · "
            "régularité à 5 minutes depuis le début du service"
        ),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Dessine la carte schématique du réseau, coloriée "
        "par état des lignes à l'heure simulée du flux."
    )
    parser.add_argument("--jour", help="journée du flux (AAAA-MM-JJ, "
                        "par défaut la dernière journée des données)")
    parser.add_argument("--heure", default=DEFAULT_CLOCK,
                        help=f"heure simulée HH:MM (défaut {DEFAULT_CLOCK})")
    parser.add_argument("--base", default="donnees/pilotage_transport.db",
                        help="base SQLite du modèle en étoile")
    parser.add_argument("--sortie", default="apercu/carte-reseau.svg",
                        help="fichier SVG à écrire")
    args = parser.parse_args(argv)

    try:
        state = network_map_snapshot(args.base, args.jour, args.heure)
        svg = live_map_svg(args.base, args.jour, args.heure)
    except ValueError as error:
        parser.exit(2, f"erreur : {error}\n")

    target = Path(args.sortie)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(svg, encoding="utf-8")

    summary = state["synthese"]
    print(
        f"Carte du réseau le {state['jour']} à {state['heure_simulee']} "
        f"(heure simulée), {state['evenements_recus']} événements reçus : "
        f"{summary['fluides']} ligne(s) fluide(s), "
        f"{summary['vigilance']} en vigilance, "
        f"{summary['critiques']} critique(s), "
        f"{summary['sans_donnees']} sans données."
    )
    for entry in state["lignes"]:
        regularity = (
            f"{_fr(entry['regularite_5min_pct'])} %"
            if entry["regularite_5min_pct"] is not None
            else "—"
        )
        print(
            f"  {entry['ligne']} · {entry['ligne_libelle']} : "
            f"{entry['etat']} ({regularity} de régularité à 5 minutes, "
            f"{entry['circulations']} circulations connues, "
            f"{entry['suppressions']} suppressions)"
        )
    print(f"Carte écrite dans {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
