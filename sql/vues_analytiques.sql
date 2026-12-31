-- Vues analytiques : les mêmes définitions que l'API et les mesures DAX.
-- Régularité = part des circulations assurées arrivées avec moins de
-- 5 minutes de retard. Les suppressions sont suivies à part.

CREATE OR REPLACE VIEW vue_regularite_mensuelle AS
SELECT
    d.month_label,
    d.year,
    d.month,
    COUNT(*) AS circulations,
    SUM(CASE WHEN f.cancelled THEN 1 ELSE 0 END) AS suppressions,
    ROUND(100.0 * AVG(CASE WHEN NOT f.cancelled AND f.delay_minutes < 5
                           THEN 1.0 ELSE 0.0 END)
          / NULLIF(AVG(CASE WHEN f.cancelled THEN 0.0 ELSE 1.0 END), 0), 1)
        AS regularite_5min_pct,
    ROUND(AVG(f.delay_minutes)::numeric, 1) AS retard_moyen_min,
    SUM(f.passengers) AS voyageurs
FROM fact_circulation f
JOIN dim_date d ON d.date_key = f.date_key
GROUP BY d.month_label, d.year, d.month
ORDER BY d.year, d.month;

CREATE OR REPLACE VIEW vue_regularite_lignes AS
SELECT
    l.line_code,
    l.line_name,
    COUNT(*) AS circulations,
    ROUND(100.0 * SUM(CASE WHEN f.cancelled THEN 1 ELSE 0 END) / COUNT(*), 2)
        AS taux_suppression_pct,
    ROUND(100.0 * SUM(CASE WHEN NOT f.cancelled AND f.delay_minutes < 5
                           THEN 1 ELSE 0 END)
          / NULLIF(SUM(CASE WHEN f.cancelled THEN 0 ELSE 1 END), 0), 1)
        AS regularite_5min_pct,
    ROUND(AVG(f.delay_minutes)::numeric, 1) AS retard_moyen_min,
    SUM(f.passengers) AS voyageurs
FROM fact_circulation f
JOIN dim_line l ON l.line_code = f.line_code
GROUP BY l.line_code, l.line_name
ORDER BY regularite_5min_pct;

CREATE OR REPLACE VIEW vue_causes_retard AS
SELECT
    c.cause_family,
    c.cause_label,
    COUNT(*) AS circulations_touchees,
    SUM(COALESCE(f.delay_minutes, 0)) AS minutes_perdues,
    SUM(CASE WHEN f.cancelled THEN 1 ELSE 0 END) AS suppressions
FROM fact_circulation f
JOIN dim_cause c ON c.cause_code = f.cause_code
GROUP BY c.cause_family, c.cause_label
ORDER BY minutes_perdues DESC;

CREATE OR REPLACE VIEW vue_retard_gares_destination AS
SELECT
    s.station_code,
    s.station_name,
    s.zone,
    COUNT(*) AS circulations,
    ROUND(100.0 * SUM(CASE WHEN f.cancelled THEN 1 ELSE 0 END) / COUNT(*), 2)
        AS taux_suppression_pct,
    ROUND(100.0 * SUM(CASE WHEN NOT f.cancelled AND f.delay_minutes < 5
                           THEN 1 ELSE 0 END)
          / NULLIF(SUM(CASE WHEN f.cancelled THEN 0 ELSE 1 END), 0), 1)
        AS regularite_5min_pct,
    ROUND(AVG(f.delay_minutes)::numeric, 1) AS retard_moyen_min,
    SUM(CASE WHEN NOT f.cancelled AND f.delay_minutes >= 15
             THEN 1 ELSE 0 END) AS arrivees_tres_en_retard,
    SUM(f.passengers) AS voyageurs
FROM fact_circulation f
JOIN dim_station s ON s.station_code = f.destination_code
GROUP BY s.station_code, s.station_name, s.zone
ORDER BY retard_moyen_min DESC;

-- Comparaison semaine à semaine : semaines ISO du lundi au dimanche,
-- variations contre la semaine précédente de semaine complète à
-- semaine complète seulement (les partielles des bords du semestre
-- sont signalées par semaine_complete = false, sans variation).
CREATE OR REPLACE VIEW vue_comparaison_hebdomadaire AS
WITH hebdomadaire AS (
    SELECT
        EXTRACT(ISOYEAR FROM date_trunc('week', f.date_key))::int
            AS annee_iso,
        EXTRACT(WEEK FROM date_trunc('week', f.date_key))::int
            AS semaine_iso,
        date_trunc('week', f.date_key)::date AS debut,
        (date_trunc('week', f.date_key) + INTERVAL '6 days')::date AS fin,
        COUNT(DISTINCT f.date_key) AS jours_presents,
        COUNT(DISTINCT f.date_key) = 7 AS semaine_complete,
        COUNT(*) AS circulations,
        ROUND(100.0 * SUM(CASE WHEN f.cancelled THEN 1 ELSE 0 END)
              / COUNT(*), 2) AS taux_suppression_pct,
        ROUND(100.0 * SUM(CASE WHEN NOT f.cancelled
                                AND f.delay_minutes < 5
                               THEN 1 ELSE 0 END)
              / NULLIF(SUM(CASE WHEN f.cancelled THEN 0 ELSE 1 END), 0), 1)
            AS regularite_5min_pct,
        ROUND(AVG(f.delay_minutes)::numeric, 1) AS retard_moyen_min,
        SUM(f.passengers) AS voyageurs
    FROM fact_circulation f
    GROUP BY date_trunc('week', f.date_key)
),
compare AS (
    SELECT
        *,
        LAG(semaine_complete) OVER (ORDER BY debut) AS complete_precedente,
        LAG(regularite_5min_pct) OVER (ORDER BY debut)
            AS regularite_precedente,
        LAG(retard_moyen_min) OVER (ORDER BY debut) AS retard_precedent,
        LAG(taux_suppression_pct) OVER (ORDER BY debut)
            AS suppression_precedente,
        LAG(voyageurs) OVER (ORDER BY debut) AS voyageurs_precedents
    FROM hebdomadaire
)
SELECT
    annee_iso,
    semaine_iso,
    debut,
    fin,
    jours_presents,
    semaine_complete,
    circulations,
    taux_suppression_pct,
    regularite_5min_pct,
    retard_moyen_min,
    voyageurs,
    CASE WHEN semaine_complete AND complete_precedente
         THEN ROUND(regularite_5min_pct - regularite_precedente, 1)
    END AS variation_regularite_points,
    CASE WHEN semaine_complete AND complete_precedente
         THEN ROUND(retard_moyen_min - retard_precedent, 1)
    END AS variation_retard_moyen_min,
    CASE WHEN semaine_complete AND complete_precedente
         THEN ROUND(taux_suppression_pct - suppression_precedente, 2)
    END AS variation_suppression_points,
    CASE WHEN semaine_complete AND complete_precedente
              AND voyageurs_precedents > 0
         THEN ROUND(100.0 * (voyageurs - voyageurs_precedents)
                    / voyageurs_precedents, 1)
    END AS variation_voyageurs_pct
FROM compare
ORDER BY debut;

-- Prévisions du retard moyen par ligne et par tranche horaire sur les
-- sept jours suivant les données : même décomposition que
-- app/forecast.py (niveau récent 28 jours × indice de tranche sur
-- 84 jours × indice du jour de semaine atténué de moitié), sur les
-- circulations assurées seulement.
CREATE OR REPLACE VIEW vue_previsions_retard AS
WITH bornes AS (
    SELECT MAX(date_key) AS derniere_date FROM fact_circulation
),
assurees AS (
    SELECT
        f.date_key,
        f.line_code,
        f.delay_minutes,
        CASE
            WHEN EXTRACT(HOUR FROM f.planned_departure) < 7
                THEN 'debut_service'
            WHEN EXTRACT(HOUR FROM f.planned_departure) < 9
                THEN 'pointe_matin'
            WHEN EXTRACT(HOUR FROM f.planned_departure) < 17
                THEN 'journee'
            WHEN EXTRACT(HOUR FROM f.planned_departure) < 19
                THEN 'pointe_soir'
            ELSE 'soiree'
        END AS tranche_code,
        EXTRACT(ISODOW FROM f.date_key)::int - 1 AS jour_semaine
    FROM fact_circulation f
    WHERE NOT f.cancelled
),
niveau AS (
    SELECT a.line_code, AVG(a.delay_minutes) AS niveau_recent_min
    FROM assurees a
    CROSS JOIN bornes b
    WHERE a.date_key > b.derniere_date - 28
      AND a.date_key <= b.derniere_date
    GROUP BY a.line_code
),
saison_ligne AS (
    SELECT a.line_code, AVG(a.delay_minutes) AS retard_saison_min
    FROM assurees a
    CROSS JOIN bornes b
    WHERE a.date_key > b.derniere_date - 84
      AND a.date_key <= b.derniere_date
    GROUP BY a.line_code
),
saison_tranche AS (
    SELECT
        a.line_code,
        a.tranche_code,
        AVG(a.delay_minutes) AS retard_tranche_min,
        COUNT(*) AS circulations_saison
    FROM assurees a
    CROSS JOIN bornes b
    WHERE a.date_key > b.derniere_date - 84
      AND a.date_key <= b.derniere_date
    GROUP BY a.line_code, a.tranche_code
),
saison_reseau AS (
    SELECT AVG(a.delay_minutes) AS retard_reseau_min
    FROM assurees a
    CROSS JOIN bornes b
    WHERE a.date_key > b.derniere_date - 84
      AND a.date_key <= b.derniere_date
),
saison_jour AS (
    SELECT a.jour_semaine, AVG(a.delay_minutes) AS retard_jour_min
    FROM assurees a
    CROSS JOIN bornes b
    WHERE a.date_key > b.derniere_date - 84
      AND a.date_key <= b.derniere_date
    GROUP BY a.jour_semaine
),
horizon AS (
    SELECT
        (b.derniere_date + s.jour) AS date_prevision,
        EXTRACT(ISODOW FROM (b.derniere_date + s.jour))::int - 1
            AS jour_semaine
    FROM bornes b
    CROSS JOIN generate_series(1, 7) AS s(jour)
)
SELECT
    h.date_prevision,
    n.line_code,
    l.line_name,
    t.tranche_code,
    ROUND(n.niveau_recent_min::numeric, 1) AS niveau_recent_min,
    ROUND((t.retard_tranche_min / sl.retard_saison_min)::numeric, 2)
        AS indice_tranche,
    ROUND((1 + 0.5 * (sj.retard_jour_min / sr.retard_reseau_min - 1))::numeric, 3)
        AS indice_jour,
    ROUND((
        n.niveau_recent_min
        * (t.retard_tranche_min / sl.retard_saison_min)
        * (1 + 0.5 * (sj.retard_jour_min / sr.retard_reseau_min - 1))
    )::numeric, 1) AS retard_moyen_prevu_min,
    t.circulations_saison
FROM horizon h
CROSS JOIN niveau n
JOIN dim_line l ON l.line_code = n.line_code
JOIN saison_ligne sl ON sl.line_code = n.line_code
JOIN saison_tranche t ON t.line_code = n.line_code
JOIN saison_jour sj ON sj.jour_semaine = h.jour_semaine
CROSS JOIN saison_reseau sr
ORDER BY h.date_prevision, retard_moyen_prevu_min DESC;
