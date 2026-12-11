"""Lectura de features para servir el modelo, desde el mismo archivo DuckDB del entrenamiento.

El mart (marts.fct_demand_features) es una cadena de vistas dbt. Para una hora t alcanza
con los recorridos de t - 9 días a t + 3 h: las features usan como mucho 168 h hacia atrás
y los targets (para mostrar lo que pasó de verdad) 3 h hacia adelante. Las vistas raw
filtran por las variables `since`, `until` y `stations` (ver ecobici.train.export), así
cada consulta calcula unos pocos días y no toda la historia.
"""

from __future__ import annotations

import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from ecobici.train import data as D

HISTORY = timedelta(days=9)
TARGET_COLUMNS = [f"target_{k}_h{h}" for k in D.KINDS for h in D.HORIZONS]


class FeatureStore:
    def __init__(self, duckdb_path: Path, memory_limit: str = "2GB") -> None:
        self.duckdb_path = Path(duckdb_path)
        self.memory_limit = memory_limit
        if not self.duckdb_path.exists():
            raise FileNotFoundError(f"no existe {self.duckdb_path}")

    def _connect(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect(str(self.duckdb_path), read_only=True)
        con.execute("SET TimeZone = 'UTC'")
        con.execute(f"SET memory_limit = '{self.memory_limit}'")
        # El archivo puede estar montado como solo lectura: si hace falta volcar, a /tmp.
        con.execute(f"SET temp_directory = '{tempfile.gettempdir()}/duckdb-api'")
        return con

    def hour_range(self) -> tuple[datetime, datetime]:
        """Primera y última hora con recorridos."""
        with self._connect() as con:
            first, last = con.execute(
                "SELECT min(hour_start), max(hour_start) FROM raw_data.trips_hourly"
            ).fetchone()
        return pd.Timestamp(first).tz_convert("UTC"), pd.Timestamp(last).tz_convert("UTC")

    def stations(self) -> pd.DataFrame:
        with self._connect() as con:
            return con.execute(
                """
                SELECT station_id::VARCHAR AS station_id, name, lat, lon
                FROM raw_data.station_information
                ORDER BY try_cast(station_id AS INTEGER) NULLS LAST, station_id
                """
            ).df()

    def rows(self, origin_hour: datetime, station_id: str | None = None) -> pd.DataFrame:
        """Filas del mart para la hora `origin_hour` (todas las estaciones, o una)."""
        t = pd.Timestamp(origin_hour).tz_convert("UTC").floor("h")
        cols = [c for c in D.MART_COLUMNS if c not in TARGET_COLUMNS] + TARGET_COLUMNS
        select = ", ".join(
            ["station_id::VARCHAR AS station_id", "origin_hour"]
            + [f"{c}::DOUBLE AS {c}" for c in cols if c not in ("station_id", "origin_hour")]
        )
        with self._connect() as con:
            con.execute("SET VARIABLE since = ?::TIMESTAMPTZ", [t - HISTORY])
            con.execute("SET VARIABLE until = ?::TIMESTAMPTZ", [t + timedelta(hours=3)])
            if station_id is not None:
                con.execute("SET VARIABLE stations = ?::VARCHAR[]", [[station_id]])
            # Columnas de una lista fija del código, no de input externo.
            df = con.execute(
                f"""
                SELECT {select}
                FROM marts.fct_demand_features
                WHERE origin_hour = ?::TIMESTAMPTZ AND has_full_history
                  AND (?::VARCHAR IS NULL OR station_id::VARCHAR = ?::VARCHAR)
                """,
                [t, station_id, station_id],
            ).df()
        df["origin_hour"] = pd.to_datetime(df["origin_hour"], utc=True)
        for c in df.columns:
            if c not in ("station_id", "origin_hour"):
                df[c] = df[c].astype(np.float64)
        return df.sort_values("station_id", ignore_index=True)
