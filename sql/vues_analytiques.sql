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
