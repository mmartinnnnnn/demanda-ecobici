-- Recorridos agregados por estación y hora: la serie que vamos a pronosticar.
-- Ocupa una fracción de raw.trips (~1,5 M filas por año en vez de ~3 M recorridos con
-- todas sus columnas), así que entra en el plan gratis de Neon.
-- source_year es el archivo del que salió la fila: un recorrido que empieza el 31/12 y
-- termina el 1/1 suma su llegada al año del archivo. Para la serie, sumar por estación y hora.
CREATE TABLE IF NOT EXISTS raw.trips_hourly (
    source_year  INTEGER     NOT NULL,
    station_id   TEXT        NOT NULL,
    hour_start   TIMESTAMPTZ NOT NULL,
    departures   INTEGER     NOT NULL DEFAULT 0,
    arrivals     INTEGER     NOT NULL DEFAULT 0,
    PRIMARY KEY (source_year, station_id, hour_start)
);

CREATE INDEX IF NOT EXISTS trips_hourly_hour_brin
    ON raw.trips_hourly USING brin (hour_start);
