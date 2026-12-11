"""Copia las tablas raw de Postgres (Neon) a un archivo DuckDB local.

Baja solo los datos crudos, que pesan poco (unos 150 MB para dos años), y las features
se arman en DuckDB con el mismo proyecto dbt. Así no se saca de Neon la tabla de
features entera, que superaría rápido los 5 GB de transferencia gratis por mes.
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path

import duckdb
import psycopg

log = logging.getLogger(__name__)

# Tabla -> (columnas, tipos DuckDB). Los timestamps se exportan en UTC.
TABLES: dict[str, list[tuple[str, str]]] = {
    "trips_hourly": [
        ("source_year", "INTEGER"),
        ("station_id", "VARCHAR"),
        ("hour_start", "TIMESTAMPTZ"),
        ("departures", "INTEGER"),
        ("arrivals", "INTEGER"),
    ],
    "station_information": [
        ("station_id", "VARCHAR"),
        ("name", "VARCHAR"),
        ("lat", "DOUBLE"),
        ("lon", "DOUBLE"),
        ("capacity", "INTEGER"),
        ("address", "VARCHAR"),
    ],
    "weather_hourly": [
        ("ts", "TIMESTAMPTZ"),
        ("temperature_c", "DOUBLE"),
        ("apparent_temp_c", "DOUBLE"),
        ("precipitation_mm", "DOUBLE"),
        ("relative_humidity", "DOUBLE"),
        ("wind_speed_kmh", "DOUBLE"),
        ("weather_code", "INTEGER"),
        ("is_forecast", "BOOLEAN"),
    ],
}


# Las tablas se guardan en raw_data y dbt lee vistas en raw. La vista de recorridos filtra
# por variables de sesión, si están definidas: `stations` (lista de ids), `since` y
# `until` (rango de horas). Así el entrenamiento arma el mart de a grupos de estaciones,
# y la API solo los días que necesita, con el filtro aplicado antes de la grilla y las
# ventanas. Sin variables, las vistas devuelven todo (dbt build y tests).
STATION_FILTERED = {"trips_hourly"}


def create_raw_views(dd: duckdb.DuckDBPyConnection) -> None:
    dd.execute("CREATE SCHEMA IF NOT EXISTS raw")
    for table in TABLES:
        where = ""
        if table in STATION_FILTERED:
            where = (
                " WHERE (getvariable('stations') IS NULL"
                " OR list_contains(getvariable('stations'), station_id))"
                " AND (getvariable('since') IS NULL OR hour_start >= getvariable('since'))"
                " AND (getvariable('until') IS NULL OR hour_start <= getvariable('until'))"
            )
        # Archivos de versiones anteriores tenían tablas (no vistas) en raw.
        kind = dd.execute(
            "SELECT table_type FROM information_schema.tables "
            "WHERE table_schema = 'raw' AND table_name = ?",
            [table],
        ).fetchone()
        if kind and kind[0] == "BASE TABLE":
            dd.execute(f"DROP TABLE raw.{table}")
        dd.execute(f"CREATE OR REPLACE VIEW raw.{table} AS SELECT * FROM raw_data.{table}{where}")
    # Límites de actividad de cada estación sobre toda la historia, recortados a since/until.
    dd.execute(
        """
        CREATE OR REPLACE VIEW raw.station_activity AS
        SELECT station_id, first_hour, last_hour
        FROM (
            SELECT
                station_id,
                greatest(min(hour_start), coalesce(getvariable('since'), min(hour_start)))
                    AS first_hour,
                least(max(hour_start), coalesce(getvariable('until'), max(hour_start)))
                    AS last_hour
            FROM raw_data.trips_hourly
            WHERE getvariable('stations') IS NULL
               OR list_contains(getvariable('stations'), station_id)
            GROUP BY station_id
        )
        WHERE first_hour <= last_hour
        """
    )


def refresh_views(duckdb_path: Path) -> None:
    """Recrea las vistas raw de un archivo ya exportado (sin volver a bajar los datos)."""
    with duckdb.connect(str(duckdb_path)) as dd:
        create_raw_views(dd)


def export_raw(dsn: str, duckdb_path: Path) -> dict[str, int]:
    """Reemplaza las tablas raw del archivo DuckDB con una copia de Postgres."""
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    with (
        psycopg.connect(dsn, connect_timeout=20) as pg,
        duckdb.connect(str(duckdb_path)) as dd,
        tempfile.TemporaryDirectory() as tmp,
    ):
        pg.execute("SET TIME ZONE 'UTC'")
        dd.execute("SET TimeZone = 'UTC'")
        dd.execute("CREATE SCHEMA IF NOT EXISTS raw_data")
        for table, columns in TABLES.items():
            names = ", ".join(c for c, _ in columns)
            csv_path = Path(tmp) / f"{table}.csv"
            with pg.cursor() as cur, csv_path.open("wb") as f:
                # Tablas y columnas salen de TABLES (constantes del código).
                sql = f"COPY (SELECT {names} FROM raw.{table}) TO STDOUT WITH (FORMAT csv, HEADER)"
                with cur.copy(sql) as copy:
                    for chunk in copy:
                        f.write(chunk)
            types = ", ".join(f"'{c}': '{t}'" for c, t in columns)
            dd.execute(f"DROP TABLE IF EXISTS raw_data.{table}")
            dd.execute(
                f"CREATE TABLE raw_data.{table} AS SELECT * FROM read_csv(?, header = true, "
                f"columns = {{{types}}})",
                [str(csv_path)],
            )
            counts[table] = dd.execute(f"SELECT count(*) FROM raw_data.{table}").fetchone()[0]
            log.info(
                "raw.%s: %d filas (%.1f MB)", table, counts[table], csv_path.stat().st_size / 1e6
            )
        create_raw_views(dd)
    return counts
