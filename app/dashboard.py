"""Tableau de bord statique du réseau : HTML autonome, graphiques SVG.

Aucune dépendance JavaScript : les graphiques sont dessinés en SVG côté
Python, la page s'ouvre telle quelle dans un navigateur et peut être
partagée ou imprimée. Servie par l'API, elle se filtre par ligne
et par mois (``/?ligne=L4&mois=5``). Un aperçu PNG est aussi produit pour la présentation
du projet.
"""

from __future__ import annotations

import html
from pathlib import Path

from app.forecast import TIME_SLOTS
from app.kpi import compute_kpis, main_insight
from app.network_map import render_network_map
from app.weekly import summarize_weeks

TEAL = "#0f766e"
TEAL_DARK = "#115e59"
AMBER = "#d97706"
RED = "#b91c1c"
INK = "#1f2937"
MUTED = "#6b7280"


def _fmt(value: float, digits: int = 1) -> str:
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def _bar_chart(items: list[tuple], max_value: float, color: str,
               unit: str = " %") -> str:
    """Barres horizontales SVG avec libellés et valeurs."""
    row_height, label_width, chart_width = 30, 210, 420
    height = row_height * len(items) + 8
    parts = [
        f'<svg viewBox="0 0 {label_width + chart_width + 70} {height}" '
        f'role="img" style="width:100%;height:auto">'
    ]
    for index, item in enumerate(items):
        label, value = item[0], item[1]
        bar_color = item[2] if len(item) > 2 else color
        y = index * row_height + 6
        width = chart_width * value / max_value if max_value else 0
        parts.append(
            f'<text x="{label_width - 10}" y="{y + 15}" text-anchor="end" '
            f'font-size="13" fill="{INK}">{html.escape(label)}</text>'
            f'<rect x="{label_width}" y="{y}" width="{width:.0f}" height="18" '
            f'rx="4" fill="{bar_color}"/>'
            f'<text x="{label_width + width + 8:.0f}" y="{y + 15}" '
            f'font-size="13" font-weight="600" fill="{INK}">'
            f'{_fmt(value)}{unit}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _line_chart(points: list[tuple[str, float]], color: str,
                highlight: int | None = None, label_every: int = 1,
                show_values: bool = True) -> str:
    """Courbe SVG avec points et valeurs.

    ``label_every`` espace les libellés de l'axe (série hebdomadaire :
    un libellé toutes les quatre semaines) et ``show_values`` masque
    les valeurs point par point quand la série est dense.
    """
    width, height, pad = 700, 240, 46
    values = [value for _label, value in points]
    low, high = min(values) - 2, max(values) + 2
    step = (width - 2 * pad) / max(1, len(points) - 1)
    if len(points) == 1:
        pad = width // 2

    def xy(index: int, value: float) -> tuple[float, float]:
        x = pad + index * step
        y = height - pad - (value - low) / (high - low) * (height - 2 * pad)
        return x, y

    coords = [xy(i, value) for i, (_l, value) in enumerate(points)]
    polyline = " ".join(f"{x:.0f},{y:.0f}" for x, y in coords)
    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" '
        f'style="width:100%;height:auto">',
        f'<polyline points="{polyline}" fill="none" stroke="{color}" '
        f'stroke-width="3" stroke-linejoin="round"/>',
    ]
    for index, ((label, value), (x, y)) in enumerate(zip(points, coords)):
        radius = 3 if not show_values else 5
        parts.append(
            f'<circle cx="{x:.0f}" cy="{y:.0f}" r="{radius}" fill="{color}"/>'
        )
        if show_values:
            parts.append(
                f'<text x="{x:.0f}" y="{y - 12:.0f}" text-anchor="middle" '
                f'font-size="13" font-weight="600" fill="{INK}">'
                f'{_fmt(value)} %</text>'
            )
        if index % label_every == 0 or index == len(points) - 1:
            parts.append(
                f'<text x="{x:.0f}" y="{height - 14}" text-anchor="middle" '
                f'font-size="12" fill="{MUTED}">{html.escape(label)}</text>'
            )
    parts.append("</svg>")
    return "".join(parts)


def render_dashboard(kpis: dict) -> str:
    global_kpi = kpis["global"]
    filters = kpis.get("filtres") or {}
    selected_line = filters.get("ligne")
    selected_month = filters.get("mois")
    scope_label = filters.get("perimetre", "Tout le réseau, tout le semestre")
    filtered = bool(selected_line or selected_month)
    cards = [
        ("Régularité à 5 min", f"{_fmt(global_kpi['regularite_5min_pct'])} %"),
        ("À l'heure (≤ 1 min)", f"{_fmt(global_kpi['a_l_heure_pct'])} %"),
        ("Retard moyen", f"{_fmt(global_kpi['retard_moyen_min'])} min"),
        ("Retard p95", f"{_fmt(global_kpi['retard_p95_min'], 0)} min"),
        ("Suppressions", f"{_fmt(global_kpi['taux_suppression_pct'], 2)} %"),
        ("Voyageurs transportés", _fmt(global_kpi["voyageurs"], 0)),
    ]
    cards_html = "".join(
        f'<div class="carte"><div class="valeur">{value}</div>'
        f'<div class="libelle">{label}</div></div>'
        for label, value in cards
    )

    # Carte schématique coloriée par la régularité de chaque ligne sur
    # le périmètre de comparaison (mois filtré, toutes les lignes).
    network_map = render_network_map(
        kpis["par_ligne"],
        title="Carte du réseau Horizon",
        subtitle=(
            "Régularité à 5 minutes par ligne · "
            + (f"mois filtré : {filters.get('mois_libelle')}"
               if selected_month else "tout le semestre")
        ),
    )
    lines_chart = _bar_chart(
        [(f"{l['line_code']} · {l['line_name']}", l["regularite_5min_pct"],
          RED if l["line_code"] == selected_line else TEAL)
         for l in kpis["par_ligne"]],
        max_value=100, color=TEAL,
    )
    causes_chart = _bar_chart(
        [(c["cause_label"], c["part_minutes_pct"]) for c in kpis["par_cause"]],
        max_value=max((c["part_minutes_pct"] for c in kpis["par_cause"]),
                      default=1),
        color=AMBER,
    ) if kpis["par_cause"] else "<p>Aucune cause de retard sur ce périmètre.</p>"
    highlight = next(
        (i for i, m in enumerate(kpis["par_mois"]) if m["month"] == selected_month),
        None,
    )
    monthly_chart = _line_chart(
        [(m["month_label"].split()[0][:4] + ".", m["regularite_5min_pct"])
         for m in kpis["par_mois"]],
        color=TEAL_DARK, highlight=highlight,
    )

    line_rows = "".join(
        f'<tr class="selectionnee">' if l["line_code"] == selected_line else "<tr>"
        f"<td>{l['line_code']} · {html.escape(l['line_name'])}</td>"
        f"<td>{_fmt(l['circulations'], 0)}</td>"
        f"<td>{_fmt(l['regularite_5min_pct'])} %</td>"
        f"<td>{_fmt(l['regularite_15min_pct'])} %</td>"
        f"<td>{_fmt(l['retard_moyen_min'])} min</td>"
        f"<td>{_fmt(l['taux_suppression_pct'], 2)} %</td>"
        f"<td>{_fmt(l['voyageurs'], 0)}</td>"
        "</tr>"
        for l in kpis["par_ligne"]
    )
    line_options = '<option value="">Toutes les lignes</option>' + "".join(
        f'<option value="{item["line_code"]}"'
        f'{" selected" if item["line_code"] == selected_line else ""}>'
        f'{item["line_code"]} · {html.escape(item["line_name"])}</option>'
        for item in filters.get("lignes_disponibles", [])
    )
    month_options = '<option value="">Tous les mois</option>' + "".join(
        f'<option value="{item["month"]}"'
        f'{" selected" if item["month"] == selected_month else ""}>'
        f'{html.escape(item["month_label"])}</option>'
        for item in filters.get("mois_disponibles", [])
    )
    reset_link = (
        '<a class="reinitialiser" href="/">Réinitialiser les filtres</a>'
        if filtered else ""
    )
    filters_html = f"""
  <section class="filtres">
    <form method="get" action="/">
      <label>Ligne
        <select name="ligne">{line_options}</select>
      </label>
      <label>Mois
        <select name="mois">{month_options}</select>
      </label>
      <button type="submit">Filtrer</button>
      {reset_link}
    </form>
    <p class="perimetre">Périmètre affiché : <strong>{html.escape(scope_label)}</strong>
       · {_fmt(global_kpi['circulations'], 0)} circulations. Les cartes, les
       causes et les gares portent sur ce périmètre ; la comparaison par
       ligne et l'évolution mensuelle gardent l'ensemble pour situer le
       périmètre (ligne ou mois choisi en rouge).</p>
  </section>
"""
    insight_title = (
        "Lecture du périmètre filtré" if filtered
        else "Le point de vigilance du semestre"
    )
    # Classement des gares de destination par retard moyen : les faits
    # ne portent que l'origine et la destination, les gares
    # intermédiaires n'ont pas d'heure d'arrivée à classer.
    stations_chart = _bar_chart(
        [(s["station_name"], s["retard_moyen_min"],
          RED if s["rang"] == 1 else AMBER)
         for s in kpis["par_gare"]],
        max_value=max((s["retard_moyen_min"] for s in kpis["par_gare"]),
                      default=1),
        color=AMBER, unit=" min",
    )
    station_rows = "".join(
        f"<tr><td>{s['rang']}</td>"
        f"<td>{html.escape(s['station_name'])} "
        f"({html.escape(s['zone'])})</td>"
        f"<td>{_fmt(s['circulations'], 0)}</td>"
        f"<td>{_fmt(s['retard_moyen_min'])} min</td>"
        f"<td>{'+' if s['ecart_retard_moyen_min'] > 0 else ''}"
        f"{_fmt(s['ecart_retard_moyen_min'])} min</td>"
        f"<td>{_fmt(s['retard_median_min'], 0)} min</td>"
        f"<td>{_fmt(s['retard_p95_min'], 0)} min</td>"
        f"<td>{_fmt(s['regularite_5min_pct'])} %</td>"
        f"<td>{_fmt(s['arrivees_tres_en_retard'], 0)} "
        f"({_fmt(s['part_arrivees_tres_en_retard_pct'])} %)</td>"
        f"<td>{_fmt(s['taux_suppression_pct'], 2)} %</td></tr>"
        for s in kpis["par_gare"]
    )

    # Comparaison semaine à semaine : série complète en courbe (filtrée
    # par ligne, pas par mois), tableau des huit dernières semaines et
    # lecture de la dernière semaine complète. Les semaines partielles
    # des bords du semestre sont signalées, sans variation.
    weeks = kpis["par_semaine"]
    weekly_summary = summarize_weeks(weeks)
    weekly_chart = _line_chart(
        [(f"S{w['semaine_iso']:02d}", w["regularite_5min_pct"])
         for w in weeks],
        color=TEAL_DARK, label_every=4, show_values=False,
    )

    def _signed(value, digits=1):
        if value is None:
            return "—"
        return ("+" if value > 0 else "") + _fmt(value, digits)

    weekly_rows = "".join(
        f"<tr><td>{w['semaine']}"
        f"{'' if w['semaine_complete'] else ' (partielle)'}</td>"
        f"<td>{w['debut']} au {w['fin']}</td>"
        f"<td>{_fmt(w['regularite_5min_pct'])} %</td>"
        f"<td>{_signed(w['variation_regularite_points'])} pt</td>"
        f"<td>{_fmt(w['retard_moyen_min'])} min</td>"
        f"<td>{_fmt(w['taux_suppression_pct'], 2)} %</td>"
        f"<td>{_fmt(w['voyageurs'], 0)}</td>"
        f"<td>{html.escape(w['tendance'])}</td></tr>"
        for w in weeks[-8:]
    )
    latest_week = weekly_summary["derniere_semaine_complete"]
    best_week = weekly_summary["meilleure_semaine"]
    worst_week = weekly_summary["pire_semaine"]
    drop_week = weekly_summary["plus_forte_baisse"]
    weekly_scope = (
        f"{selected_line} · {filters.get('ligne_libelle')}"
        if selected_line else "tout le réseau"
    )
    weekly_reading = (
        f"Dernière semaine complète {latest_week['semaine']} : "
        f"{_fmt(latest_week['regularite_5min_pct'])} % de régularité "
        f"({_signed(latest_week['variation_regularite_points'])} pt "
        f"contre la semaine précédente, {latest_week['tendance']}). "
        f"Meilleure semaine complète : {best_week['semaine']} "
        f"({_fmt(best_week['regularite_5min_pct'])} %) ; pire : "
        f"{worst_week['semaine']} "
        f"({_fmt(worst_week['regularite_5min_pct'])} %)."
    )
    if drop_week:
        weekly_reading += (
            f" Plus forte baisse d'une semaine à l'autre : "
            f"{drop_week['semaine']} "
            f"({_signed(drop_week['variation_regularite_points'])} pt)."
        )

    # Prévisions de retard par ligne et par tranche horaire sur les
    # sept jours suivant les données : matrice ligne × tranche, la
    # cellule la plus à risque en rouge, validation en rétro-test.
    # Filtrées par ligne comme la comparaison hebdomadaire ; le mois
    # filtré, passé, ne concerne pas une prévision.
    forecast = kpis["previsions"]
    forecast_cells = {
        (cell["line_code"], cell["tranche_code"]): cell
        for cell in forecast["par_ligne_tranche"]
    }
    forecast_lines = sorted(
        {cell["line_code"] for cell in forecast["par_ligne_tranche"]},
        key=lambda code: -forecast_cells[(code, TIME_SLOTS[0][0])][
            "niveau_recent_min"
        ],
    )
    riskiest = forecast["synthese"]["cellule_la_plus_a_risque"]
    validation = forecast["validation"]

    def _forecast_cell(code, slot):
        cell = forecast_cells[(code, slot)]
        css = (
            ' class="risque"'
            if (code, slot) == (riskiest["line_code"],
                                riskiest["tranche_code"])
            else ""
        )
        return f"<td{css}>{_fmt(cell['retard_moyen_prevu_min'])} min</td>"

    forecast_rows = "".join(
        f"<tr><td>{code} · "
        f"{html.escape(forecast_cells[(code, TIME_SLOTS[0][0])]['line_name'])}"
        f"</td>"
        + "".join(_forecast_cell(code, slot)
                  for slot, _label, _start, _end in TIME_SLOTS)
        + "</tr>"
        for code in forecast_lines
    )
    forecast_header = "".join(
        f"<th>{html.escape(label)}</th>"
        for _slot, label, _start, _end in TIME_SLOTS
    )
    forecast_reading = (
        f"Du {forecast['horizon']['debut']} au "
        f"{forecast['horizon']['fin']}, la cellule la plus à risque est "
        f"{riskiest['line_code']} · {riskiest['line_name']} en "
        f"{riskiest['tranche_label'].lower()} : "
        f"{_fmt(riskiest['retard_moyen_prevu_min'])} min de retard moyen "
        f"prévu (fourchette indicative "
        f"{_fmt(riskiest['fourchette_basse_min'])}-"
        f"{_fmt(riskiest['fourchette_haute_min'])} min). "
        f"Rétro-test du {validation['debut_test']} au "
        f"{validation['fin_test']} : erreur moyenne absolue "
        f"{_fmt(validation['erreur_moyenne_absolue_min'], 2)} min, "
        f"contre {_fmt(validation['erreur_naif_historique_min'], 2)} min "
        f"pour la moyenne d'historique."
    )

    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PilotageTransport — régularité du réseau Horizon</title>
<style>
  body {{ font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
         margin: 0; background: #f3f6f6; color: {INK}; }}
  header {{ background: {TEAL_DARK}; color: #fff; padding: 28px 32px; }}
  header h1 {{ margin: 0 0 6px; font-size: 26px; }}
  header p {{ margin: 0; opacity: .88; }}
  main {{ max-width: 1080px; margin: 0 auto; padding: 24px 20px 40px; }}
  .cartes {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
             gap: 14px; margin-bottom: 18px; }}
  .carte {{ background: #fff; border-radius: 12px; padding: 16px;
            box-shadow: 0 1px 3px rgba(0,0,0,.08); }}
  .valeur {{ font-size: 26px; font-weight: 700; color: {TEAL_DARK}; }}
  .libelle {{ color: {MUTED}; font-size: 13px; margin-top: 4px; }}
  section {{ background: #fff; border-radius: 12px; padding: 20px 24px;
             margin-bottom: 18px; box-shadow: 0 1px 3px rgba(0,0,0,.08); }}
  h2 {{ margin: 0 0 14px; font-size: 18px; }}
  .insight {{ border-left: 5px solid {RED}; background: #fef2f2;
              padding: 14px 18px; border-radius: 8px; line-height: 1.55; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #e5e7eb; }}
  th {{ color: {MUTED}; font-weight: 600; }}
  footer {{ color: {MUTED}; font-size: 13px; text-align: center; }}
  .filtres form {{ display: flex; flex-wrap: wrap; gap: 14px; align-items: end; }}
  .filtres label {{ display: flex; flex-direction: column; gap: 5px;
                    font-size: 13px; color: {MUTED}; font-weight: 600; }}
  .filtres select {{ font-size: 15px; padding: 8px 10px; border-radius: 8px;
                     border: 1px solid #d1d5db; background: #fff; color: {INK}; }}
  .filtres button {{ font-size: 15px; padding: 9px 18px; border: 0;
                     border-radius: 8px; background: {TEAL}; color: #fff;
                     font-weight: 600; cursor: pointer; }}
  .reinitialiser {{ color: {TEAL_DARK}; font-size: 14px; padding-bottom: 10px; }}
  .perimetre {{ color: {MUTED}; font-size: 13px; line-height: 1.5;
                margin: 14px 0 0; }}
  tr.selectionnee td {{ background: #fef2f2; font-weight: 600; }}
  td.risque {{ background: #fef2f2; color: {RED}; font-weight: 700; }}
</style>
</head>
<body>
<header>
  <h1>PilotageTransport — régularité du réseau Horizon</h1>
  <p>{html.escape(scope_label)} · {_fmt(global_kpi['circulations'], 0)}
     circulations analysées · données de démonstration simulées</p>
</header>
<main>
  {filters_html}
  <div class="cartes">{cards_html}</div>

  <section>
    <h2>{insight_title}</h2>
    <p class="insight">{html.escape(main_insight(kpis))}</p>
    <p>En heure de pointe, la régularité tombe à
       {_fmt(kpis['pointe']['regularite_5min_pct'])} %, contre
       {_fmt(kpis['creuse']['regularite_5min_pct'])} % en heure creuse.</p>
  </section>

  <section>
    <h2>Carte du réseau, état des lignes</h2>
    {network_map}
    <p class="perimetre">Plan schématique (pas géographique) : chaque ligne
       est coloriée selon sa régularité à 5 minutes, avec les seuils des
       alertes — fluide à 60 % et plus, vigilance entre 50 et 60 %,
       critique sous 50 %. Les gares en anneau double sont les
       correspondances. La même carte, à l'heure simulée du flux, est
       servie sur <code>/carte.svg?jour=2026-06-17&amp;heure=18:30</code>.</p>
  </section>

  <section>
    <h2>Régularité à 5 minutes par ligne</h2>
    {lines_chart}
  </section>

  <section>
    <h2>Évolution mensuelle de la régularité</h2>
    {monthly_chart}
  </section>

  <section>
    <h2>Comparaison semaine à semaine</h2>
    {weekly_chart}
    <p>{html.escape(weekly_reading)}</p>
    <table>
      <tr><th>Semaine</th><th>Période</th><th>Rég. 5 min</th>
          <th>Variation</th><th>Retard moyen</th><th>Suppressions</th>
          <th>Voyageurs</th><th>Tendance</th></tr>
      {weekly_rows}
    </table>
    <p class="perimetre">Semaines ISO du lundi au dimanche, pour
       {html.escape(weekly_scope)} sur tout le semestre (le filtre mois
       ne tronque pas les semaines à cheval). Variations en points de
       régularité contre la semaine précédente, de semaine complète à
       semaine complète seulement : les semaines partielles des bords du
       semestre sont signalées et exclues. Tendance : amélioration à
       partir de +1 point, dégradation à partir de -1 point. Série
       complète sur <code>/kpi/semaines</code>.</p>
  </section>

  <section>
    <h2>Prévisions de retard par ligne et par tranche horaire</h2>
    <p>{html.escape(forecast_reading)}</p>
    <table>
      <tr><th>Ligne</th>{forecast_header}</tr>
      {forecast_rows}
    </table>
    <p class="perimetre">Retard moyen prévu sur les sept jours suivant
       les données ({forecast['horizon']['debut']} au
       {forecast['horizon']['fin']}), pour {html.escape(weekly_scope)} :
       niveau récent de la ligne (moyenne mobile 28 jours) × indice de
       tranche horaire (12 semaines) × indice du jour de semaine
       atténué de moitié. C'est la prévision d'un retard moyen de
       cellule, pas d'une circulation précise ; les suppressions ne
       sont pas prévues. Fourchettes indicatives et détail jour par
       jour sur <code>/kpi/previsions</code>.</p>
  </section>

  <section>
    <h2>Causes de retard (part des minutes perdues)</h2>
    {causes_chart}
  </section>

  <section>
    <h2>Détail par ligne</h2>
    <table>
      <tr><th>Ligne</th><th>Circulations</th><th>Rég. 5 min</th>
          <th>Rég. 15 min</th><th>Retard moyen</th><th>Suppressions</th>
          <th>Voyageurs</th></tr>
      {line_rows}
    </table>
  </section>

  <section>
    <h2>Classement des gares de destination par retard moyen</h2>
    {stations_chart}
    <table>
      <tr><th>Rang</th><th>Gare de destination</th><th>Circulations</th>
          <th>Retard moyen</th><th>Écart au périmètre</th><th>Médian</th>
          <th>p95</th><th>Rég. 5 min</th>
          <th>Arrivées à 15 min et plus</th><th>Suppressions</th></tr>
      {station_rows}
    </table>
    <p class="perimetre">Seules les gares de destination sont classées :
       les faits portent l'origine et la destination de chaque
       circulation, les gares intermédiaires du plan schématique n'ont
       pas d'heure d'arrivée dans les données. Retard moyen sur les
       circulations assurées, suppressions suivies à part ; le même
       classement est servi sur <code>/kpi/gares</code>.</p>
  </section>

  <footer>Réseau fictif, données simulées à graine fixe — aucun lien avec un
  exploitant réel. Définitions : régularité calculée sur les circulations
  assurées, suppressions suivies à part.</footer>
</main>
</body>
</html>
"""


def write_dashboard(db_path: str | Path, output: str | Path,
                    line: str | None = None,
                    month: int | None = None) -> Path:
    kpis = compute_kpis(db_path, line=line, month=month)
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_dashboard(kpis), encoding="utf-8")
    return target


def write_preview_png(db_path: str | Path, output: str | Path) -> Path | None:
    """Aperçu PNG du tableau de bord pour la présentation du projet.

    Dessiné avec Pillow quand il est disponible ; sinon on s'en passe,
    le HTML reste la référence.
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None

    kpis = compute_kpis(db_path)
    global_kpi = kpis["global"]
    width, height = 1200, 627
    image = Image.new("RGB", (width, height), "#f3f6f6")
    draw = ImageDraw.Draw(image)

    def font(size: int, bold: bool = False):
        candidates = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
            else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
        for candidate in candidates:
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
        return ImageFont.load_default()

    draw.rectangle([0, 0, width, 118], fill=TEAL_DARK)
    draw.text((44, 30), "PilotageTransport", font=font(40, True), fill="#ffffff")
    draw.text(
        (44, 80),
        "Régularité du réseau Horizon · janvier à juin 2026 · données simulées",
        font=font(20), fill="#d7ecea",
    )

    cards = [
        ("Régularité 5 min", f"{_fmt(global_kpi['regularite_5min_pct'])} %"),
        ("Retard moyen", f"{_fmt(global_kpi['retard_moyen_min'])} min"),
        ("Suppressions", f"{_fmt(global_kpi['taux_suppression_pct'], 2)} %"),
        ("Voyageurs", _fmt(global_kpi["voyageurs"], 0)),
    ]
    card_width = (width - 88 - 3 * 18) // 4
    for index, (label, value) in enumerate(cards):
        x = 44 + index * (card_width + 18)
        draw.rounded_rectangle([x, 142, x + card_width, 252], 14, fill="#ffffff")
        draw.text((x + 20, 162), value, font=font(34, True), fill=TEAL_DARK)
        draw.text((x + 20, 212), label, font=font(18), fill=MUTED)

    draw.rounded_rectangle([44, 282, width - 44, 583], 14, fill="#ffffff")
    draw.text((70, 304), "Régularité à 5 minutes par ligne",
              font=font(24, True), fill=INK)
    y = 350
    for line in kpis["par_ligne"]:
        label = f"{line['line_code']} · {line['line_name']}"
        draw.text((70, y), label, font=font(19), fill=INK)
        bar_x, bar_max = 430, 560
        bar_width = bar_max * line["regularite_5min_pct"] / 100
        color = RED if line["regularite_5min_pct"] < 60 else TEAL
        draw.rounded_rectangle([bar_x, y + 2, bar_x + bar_width, y + 22], 6, fill=color)
        draw.text(
            (bar_x + bar_width + 14, y),
            f"{_fmt(line['regularite_5min_pct'])} %",
            font=font(19, True), fill=INK,
        )
        y += 38

    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target)
    return target


if __name__ == "__main__":
    from app.etl import run_pipeline

    run_pipeline()
    print(write_dashboard("donnees/pilotage_transport.db", "apercu/tableau-de-bord.html"))
    print(write_preview_png("donnees/pilotage_transport.db", "apercu/apercu-kpi.png"))
