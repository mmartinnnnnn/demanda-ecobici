"""Lectura de la tabla de features (marts.fct_demand_features) desde DuckDB.

El mart es ancho: tiene columnas por horizonte (dep_1w_h1, dep_1w_h2, ...). Para entrenar
un modelo por horizonte, `horizon_frame` arma una vista con nombres genéricos
(same_hour_1w, precip_target, ...), así los seis modelos comparten el mismo esquema.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

HORIZONS = (1, 2, 3)
KINDS = ("dep", "arr")
BA_TZ = "America/Argentina/Buenos_Aires"

# Features que no dependen del horizonte.
BASE_FEATURES = [
    "lat",
    "lon",
    "hour_of_day",
    "day_of_week",
    "month",
    "is_weekend",
    "is_holiday",
    "dep_lag0",
    "dep_lag1",
    "dep_lag2",
    "arr_lag0",
    "arr_lag1",
    "arr_lag2",
    "dep_roll3",
    "dep_roll24",
    "dep_roll168",
    "arr_roll3",
    "arr_roll24",
    "arr_roll168",
    "temp_c_lag0",
    "precip_mm_lag0",
    "temp_c_h1",
    "wind_kmh_h1",
]

# Nombre genérico -> plantilla de la columna del mart para el horizonte h.
HORIZON_FEATURES = {
    "dep_same_hour_1d": "dep_1d_h{h}",
    "dep_same_hour_1w": "dep_1w_h{h}",
    "arr_same_hour_1d": "arr_1d_h{h}",
    "arr_same_hour_1w": "arr_1w_h{h}",
    "precip_target": "precip_mm_h{h}",
}

# Agregadas en `horizon_frame`.
DERIVED_FEATURES = ["target_hour", "target_day_type", "hist_avg"]

MART_COLUMNS = (
    ["station_id", "origin_hour"]
    + BASE_FEATURES
    + sorted({tpl.format(h=h) for tpl in HORIZON_FEATURES.values() for h in HORIZONS})
    + [f"target_{k}_h{h}" for k in KINDS for h in HORIZONS]
)


def load_mart(
    duckdb_path: Path, memory_limit: str = "5GB", station_batch: int = 40
) -> pd.DataFrame:
    """Filas con una semana de historia y los tres targets definidos, en float32.

    El mart es una cadena de vistas con funciones de ventana sobre millones de filas.
    Para que entre en un runner gratis (16 GB): DuckDB tiene un tope de memoria y vuelca
    a disco lo que no entra, castea a float32 en SQL y se lee por grupos de estaciones.
    """
    numeric = [c for c in MART_COLUMNS if c not in ("station_id", "origin_hour")]
    select = ", ".join(
        ["station_id::VARCHAR AS station_id", "origin_hour"]
        + [f"{c}::FLOAT AS {c}" for c in numeric]
    )
    spill = Path(duckdb_path).with_suffix(".tmp")
    with duckdb.connect(str(duckdb_path), read_only=True) as con:
        con.execute("SET TimeZone = 'UTC'")
        con.execute(f"SET memory_limit = '{memory_limit}'")
        con.execute(f"SET temp_directory = '{spill}'")
        con.execute("SET preserve_insertion_order = false")
        stations = [
            r[0]
            for r in con.execute(
                # De la tabla cruda: un DISTINCT sobre el mart lo calcularía entero.
                "SELECT DISTINCT station_id::VARCHAR FROM raw.trips_hourly ORDER BY 1"
            ).fetchall()
        ]
        parts = []
        # Las ventanas del mart están particionadas por estación: de a grupos de estaciones,
        # DuckDB empuja el filtro hasta las tablas crudas y cada consulta entra en memoria.
        for i in range(0, len(stations), station_batch):
            group = stations[i : i + station_batch]
            # Columnas de una lista fija del código, no de input externo.
            part = con.execute(
                f"""
                SELECT {select}
                FROM marts.fct_demand_features
                WHERE has_full_history
                  AND target_dep_h3 IS NOT NULL
                  AND station_id::VARCHAR IN (SELECT unnest(?::VARCHAR[]))
                """,
                [group],
            ).df()
            part["station_id"] = part["station_id"].astype("category")
            parts.append(part)
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=MART_COLUMNS)
    del parts
    df["station_id"] = df["station_id"].astype(str).astype("category")
    df["origin_hour"] = pd.to_datetime(df["origin_hour"], utc=True)
    for c in numeric:
        df[c] = df[c].astype(np.float32)
    df = df.sort_values(["origin_hour", "station_id"], ignore_index=True)
    return df[MART_COLUMNS]


def target_calendar(origin_hour: pd.Series, h: int, holidays: set) -> tuple[pd.Series, pd.Series]:
    """Hora local y tipo de día (0 hábil, 1 fin de semana, 2 feriado) de la hora objetivo."""
    local = (origin_hour + pd.Timedelta(hours=h)).dt.tz_convert(BA_TZ)
    hour = local.dt.hour.astype(np.int8)
    day_type = np.where(local.dt.day_of_week >= 5, 1, 0).astype(np.int8)
    if holidays:
        is_hol = local.dt.date.isin(holidays).to_numpy()
        day_type = np.where(is_hol, 2, day_type).astype(np.int8)
    return hour, pd.Series(day_type, index=origin_hour.index)


def horizon_frame(df: pd.DataFrame, kind: str, h: int, holidays: set) -> pd.DataFrame:
    """Vista de un horizonte: features genéricas + target `y`."""
    out = df[["station_id", "origin_hour", *BASE_FEATURES]].copy()
    for name, tpl in HORIZON_FEATURES.items():
        out[name] = df[tpl.format(h=h)]
    out["target_hour"], out["target_day_type"] = target_calendar(df["origin_hour"], h, holidays)
    out["y"] = df[f"target_{kind}_h{h}"]
    return out


def fit_hist_avg(train: pd.DataFrame) -> pd.DataFrame:
    """Promedio histórico del target por estación, tipo de día y hora objetivo.

    Es a la vez un baseline fuerte y una feature (target encoding). Se calcula solo con
    el período de entrenamiento de cada fold, para no filtrar información del test.
    """
    keys = ["station_id", "target_day_type", "target_hour"]
    return (
        train.groupby(keys, observed=True)["y"]
        .mean()
        .astype(np.float32)
        .rename("hist_avg")
        .reset_index()
    )


def apply_hist_avg(frame: pd.DataFrame, table: pd.DataFrame) -> pd.Series:
    keys = ["station_id", "target_day_type", "target_hour"]
    merged = frame[keys].merge(table, on=keys, how="left")
    # Combinaciones nunca vistas (estación nueva, feriado raro): promedio de la estación.
    fallback = frame[["station_id"]].merge(
        table.groupby("station_id", observed=True)["hist_avg"].mean().rename("fb").reset_index(),
        on="station_id",
        how="left",
    )["fb"]
    values = merged["hist_avg"].fillna(fallback).fillna(0).to_numpy(np.float32)
    return pd.Series(values, index=frame.index)


def model_features() -> list[str]:
    return ["station_id", *BASE_FEATURES, *HORIZON_FEATURES, *DERIVED_FEATURES]
