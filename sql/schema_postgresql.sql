-- Modèle en étoile PilotageTransport pour PostgreSQL.
-- La démonstration locale charge la même structure en SQLite (app/etl.py) ;
-- dans Docker Compose, app/postgres_loader.py recopie dimensions et faits
-- dans ce schéma, que Power BI interroge ensuite en import.

CREATE TABLE IF NOT EXISTS dim_date (
    date_key    DATE PRIMARY KEY,
    year        INTEGER NOT NULL,
    month       INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    month_label TEXT NOT NULL,
    weekday     INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    is_weekend  BOOLEAN NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_line (
    line_code        TEXT PRIMARY KEY,
    line_name        TEXT NOT NULL,
    origin_name      TEXT NOT NULL,
    destination_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_station (
    station_code TEXT PRIMARY KEY,
    station_name TEXT NOT NULL,
    zone         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_cause (
    cause_code   TEXT PRIMARY KEY,
    cause_label  TEXT NOT NULL,
    cause_family TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_circulation (
    circulation_id    TEXT PRIMARY KEY,
    date_key          DATE NOT NULL REFERENCES dim_date (date_key),
    line_code         TEXT NOT NULL REFERENCES dim_line (line_code),
    origin_code       TEXT NOT NULL REFERENCES dim_station (station_code),
    destination_code  TEXT NOT NULL REFERENCES dim_station (station_code),
    cause_code        TEXT REFERENCES dim_cause (cause_code),
    planned_departure TIMESTAMP NOT NULL,
    planned_arrival   TIMESTAMP NOT NULL,
    actual_arrival    TIMESTAMP,
    delay_minutes     INTEGER CHECK (delay_minutes >= 0),
    cancelled         BOOLEAN NOT NULL,
    passengers        INTEGER NOT NULL CHECK (passengers >= 0),
    is_peak           BOOLEAN NOT NULL,
    -- Une circulation supprimée n'a ni arrivée réelle ni retard mesuré.
    CONSTRAINT suppression_coherente CHECK (
        (cancelled AND actual_arrival IS NULL AND delay_minutes IS NULL)
        OR (NOT cancelled AND actual_arrival IS NOT NULL AND delay_minutes IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_fact_date ON fact_circulation (date_key);
CREATE INDEX IF NOT EXISTS idx_fact_line ON fact_circulation (line_code);
CREATE INDEX IF NOT EXISTS idx_fact_cause ON fact_circulation (cause_code);
