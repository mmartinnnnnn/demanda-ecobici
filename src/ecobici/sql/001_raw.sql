-- Esquema raw: datos tal como llegan del feed GBFS, tipados y deduplicados.
-- Idempotente: se puede correr varias veces.

CREATE SCHEMA IF NOT EXISTS raw;

-- Un snapshot por estación cada vez que la estación reporta un estado nuevo.
-- La clave (station_id, last_reported) hace que reingestar el mismo feed no duplique filas.
CREATE TABLE IF NOT EXISTS raw.station_status (
    station_id           TEXT        NOT NULL,
    last_reported        TIMESTAMPTZ NOT NULL,
    num_bikes_available  INTEGER     NOT NULL,
    num_bikes_disabled   INTEGER,
    num_docks_available  INTEGER,
    num_docks_disabled   INTEGER,
    is_installed         BOOLEAN,
    is_renting           BOOLEAN,
    is_returning         BOOLEAN,
    status               TEXT,
    feed_last_updated    TIMESTAMPTZ NOT NULL,
    ingested_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (station_id, last_reported)
);

CREATE INDEX IF NOT EXISTS station_status_last_reported_idx
    ON raw.station_status (last_reported);

-- Metadata de estaciones. Se pisa con el último valor (upsert) y se guarda cuándo cambió.
CREATE TABLE IF NOT EXISTS raw.station_information (
    station_id     TEXT PRIMARY KEY,
    name           TEXT        NOT NULL,
    lat            DOUBLE PRECISION NOT NULL,
    lon            DOUBLE PRECISION NOT NULL,
    capacity       INTEGER,
    address        TEXT,
    post_code      TEXT,
    groups         TEXT[],
    first_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Una fila por corrida de ingesta: sirve para detectar huecos y monitorear el pipeline.
CREATE TABLE IF NOT EXISTS raw.ingestion_runs (
    run_id         BIGSERIAL PRIMARY KEY,
    feed           TEXT        NOT NULL,
    started_at     TIMESTAMPTZ NOT NULL,
    finished_at    TIMESTAMPTZ NOT NULL,
    rows_received  INTEGER     NOT NULL,
    rows_inserted  INTEGER     NOT NULL
);
