-- Recorridos históricos (BA Data) y clima horario (Open-Meteo). Idempotente.

-- Un recorrido por fila. Los archivos de BA Data cambian de columnas entre años,
-- así que acá ya llegan normalizados. Se recarga por año completo (source_year).
CREATE TABLE IF NOT EXISTS raw.trips (
    trip_id            TEXT,
    started_at         TIMESTAMPTZ NOT NULL,
    ended_at           TIMESTAMPTZ,
    duration_s         INTEGER,
    origin_station_id  TEXT        NOT NULL,
    dest_station_id    TEXT,
    user_id            TEXT,
    bike_model         TEXT,
    gender             TEXT,
    source_year        INTEGER     NOT NULL,
    loaded_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS trips_source_year_idx ON raw.trips (source_year);
CREATE INDEX IF NOT EXISTS trips_origin_started_idx ON raw.trips (origin_station_id, started_at);
CREATE INDEX IF NOT EXISTS trips_dest_ended_idx ON raw.trips (dest_station_id, ended_at);

-- Clima horario en el centro de la ciudad. Una fila por hora (UTC).
-- is_forecast = true si el valor era un pronóstico cuando se guardó; un dato
-- observado posterior lo reemplaza.
CREATE TABLE IF NOT EXISTS raw.weather_hourly (
    ts                 TIMESTAMPTZ PRIMARY KEY,
    temperature_c      DOUBLE PRECISION,
    apparent_temp_c    DOUBLE PRECISION,
    precipitation_mm   DOUBLE PRECISION,
    relative_humidity  DOUBLE PRECISION,
    wind_speed_kmh     DOUBLE PRECISION,
    weather_code       INTEGER,
    is_forecast        BOOLEAN     NOT NULL,
    source             TEXT        NOT NULL,
    fetched_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
