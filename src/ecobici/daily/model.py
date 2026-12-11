"""Modelo "por día y hora": predice salidas y llegadas de cualquier hora futura.

A diferencia del modelo de 1 a 3 h, no usa lo que pasó en las últimas horas (los
recorridos se publican una vez por mes). Usa solo lo que se conoce de antemano:

- calendario en hora local (hora, día de la semana, feriado, mes);
- clima de esa hora (en producción, el pronóstico de Open-Meteo);
- el patrón de la estación: promedio histórico por tipo de día y hora, y su nivel de
  actividad en los últimos 28 días con datos.

Este módulo solo depende de numpy, pandas y xgboost: lo usan el entrenamiento y el
dashboard (que pronostica en vivo con el clima del día).
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb

TZ = "America/Argentina/Buenos_Aires"
KINDS = {"dep": "departures", "arr": "arrivals"}
WEATHER = ["temperature_c", "precipitation_mm", "wind_speed_kmh", "relative_humidity"]
# El nivel de una estación se mide con los 28 días que terminan `LEVEL_GAP_DAYS` antes de
# la fecha a predecir: imita usar datos de hace un par de semanas, como pasa en producción.
LEVEL_DAYS = 28
LEVEL_GAP_DAYS = 14
FEATURES = [
    "station_id",
    "lat",
    "lon",
    "hour",
    "day_of_week",
    "day_type",
    "month",
    *WEATHER,
    "hist",
    "level",
]


def calendar(hours: pd.Series, holidays: set[date]) -> pd.DataFrame:
    """Calendario local de cada hora UTC. day_type: 0 hábil, 1 fin de semana, 2 feriado."""
    local = pd.to_datetime(hours, utc=True).dt.tz_convert(TZ)
    day_type = np.where(local.dt.day_of_week >= 5, 1, 0)
    if holidays:
        day_type = np.where(local.dt.date.isin(holidays), 2, day_type)
    return pd.DataFrame(
        {
            "hour": local.dt.hour.astype(np.int8),
            "day_of_week": local.dt.day_of_week.astype(np.int8),
            "day_type": day_type.astype(np.int8),
            "month": local.dt.month.astype(np.int8),
            "local_date": local.dt.date,
        },
        index=hours.index,
    )


def fit_hist(frame: pd.DataFrame) -> pd.DataFrame:
    """Promedio por estación, tipo de día y hora local, para salidas y llegadas."""
    return (
        frame.groupby(["station_id", "day_type", "hour"], observed=True)[["dep", "arr"]]
        .mean()
        .astype(np.float32)
        .add_prefix("hist_")
        .reset_index()
    )


def station_level(frame: pd.DataFrame, until: pd.Timestamp) -> pd.DataFrame:
    """Demanda media por hora de cada estación en los 28 días anteriores a `until`."""
    since = until - pd.Timedelta(days=LEVEL_DAYS)
    win = frame[(frame["hour_start"] >= since) & (frame["hour_start"] < until)]
    return (
        win.groupby("station_id", observed=True)[["dep", "arr"]]
        .mean()
        .astype(np.float32)
        .add_prefix("level_")
        .reset_index()
    )


def rolling_level(frame: pd.DataFrame) -> pd.DataFrame:
    """Nivel por estación y fecha: media de los 28 días que terminan 14 días antes."""
    daily = (
        frame.groupby(["station_id", "local_date"], observed=True)[["dep", "arr"]]
        .mean()
        .reset_index()
        .sort_values(["station_id", "local_date"])
    )
    g = daily.groupby("station_id", observed=True)
    for k in KINDS:
        daily[f"level_{k}"] = g[k].transform(
            lambda s: s.rolling(LEVEL_DAYS, min_periods=7).mean().shift(LEVEL_GAP_DAYS)
        )
    return daily[["station_id", "local_date", "level_dep", "level_arr"]]


def assemble(
    rows: pd.DataFrame,
    kind: str,
    hist: pd.DataFrame,
    level: pd.DataFrame,
    level_by_date: bool,
    categories: list[str],
) -> pd.DataFrame:
    """Matriz de features para `kind` ('dep' o 'arr').

    `rows` tiene station_id, lat, lon, calendario y clima. `level` es por estación (o por
    estación y fecha si `level_by_date`).
    """
    keys = ["station_id", "local_date"] if level_by_date else ["station_id"]
    x = rows.merge(hist, on=["station_id", "day_type", "hour"], how="left").merge(
        level, on=keys, how="left"
    )
    out = x[[c for c in FEATURES if c not in ("hist", "level")]].copy()
    out["hist"] = x[f"hist_{kind}"].to_numpy()
    out["level"] = x[f"level_{kind}"].to_numpy()
    out["station_id"] = pd.Categorical(out["station_id"].astype(str), categories=categories)
    for c in out.columns:
        if c != "station_id":
            out[c] = out[c].astype(np.float32)
    return out


class DailyModel:
    """Bundle: dos boosters (salidas y llegadas), promedios, niveles y estaciones."""

    def __init__(
        self,
        boosters: dict[str, xgb.Booster],
        hist: pd.DataFrame,
        levels: pd.DataFrame,
        stations: pd.DataFrame,
        meta: dict,
    ) -> None:
        self.boosters, self.hist, self.levels = boosters, hist, levels
        self.stations, self.meta = stations, meta
        self.holidays = {date.fromisoformat(d) for d in meta.get("holidays", [])}

    def save(self, out: Path, prefix: str = "daily_") -> None:
        out.mkdir(parents=True, exist_ok=True)
        for k, b in self.boosters.items():
            b.save_model(out / f"{prefix}{k}.json")
        self.hist.to_parquet(out / f"{prefix}hist.parquet", index=False)
        self.levels.to_parquet(out / f"{prefix}levels.parquet", index=False)
        self.stations.to_parquet(out / f"{prefix}stations.parquet", index=False)
        (out / f"{prefix}meta.json").write_text(json.dumps(self.meta, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path, prefix: str = "daily_") -> DailyModel:
        boosters = {}
        for k in KINDS:
            b = xgb.Booster()
            b.load_model(path / f"{prefix}{k}.json")
            boosters[k] = b
        return cls(
            boosters,
            pd.read_parquet(path / f"{prefix}hist.parquet"),
            pd.read_parquet(path / f"{prefix}levels.parquet"),
            pd.read_parquet(path / f"{prefix}stations.parquet"),
            json.loads((path / f"{prefix}meta.json").read_text(encoding="utf-8")),
        )

    def predict(self, weather: pd.DataFrame) -> pd.DataFrame:
        """Pronóstico para todas las estaciones en las horas de `weather`.

        `weather` tiene hour_start (UTC) y las columnas de WEATHER. Devuelve una fila por
        estación y hora con dep y arr pronosticadas.
        """
        w = weather[["hour_start", *WEATHER]].copy()
        w["hour_start"] = pd.to_datetime(w["hour_start"], utc=True)
        w = w.join(calendar(w["hour_start"], self.holidays))
        rows = self.stations[["station_id", "lat", "lon"]].merge(w, how="cross")
        out = rows[["station_id", "hour_start"]].copy()
        categories = self.meta["station_categories"]
        for k, booster in self.boosters.items():
            x = assemble(rows, k, self.hist, self.levels, False, categories)
            out[k] = booster.predict(xgb.DMatrix(x, enable_categorical=True))
        return out
