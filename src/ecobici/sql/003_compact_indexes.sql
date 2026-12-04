-- Índice de tiempo liviano para raw.station_status.
-- Las filas llegan en orden de tiempo, así que un índice BRIN ocupa una fracción de lo
-- que ocupa un B-tree y sirve igual para filtrar por rango de fechas. Importa en planes
-- gratis con 1 GB de almacenamiento (Neon).
DROP INDEX IF EXISTS raw.station_status_last_reported_idx;
CREATE INDEX IF NOT EXISTS station_status_last_reported_brin
    ON raw.station_status USING brin (last_reported);
