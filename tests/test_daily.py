"""Modelo por día y hora: backtest, guardado y pronóstico sobre una grilla sintética."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("xgboost")

from ecobici.daily import model as M  # noqa: E402
from ecobici.daily import train as T  # noqa: E402


def fake_frame(n_stations: int = 4, days: int = 75, seed: int = 0) -> pd.DataFrame:
    """Mismo esquema que load_frame: demanda con patrón horario y menos uso con lluvia."""
    rng = np.random.default_rng(seed)
    hours = pd.date_range("2025-01-01", periods=days * 24, freq="h", tz="UTC")
    idx = pd.MultiIndex.from_product(
        [hours, [f"st{i}" for i in range(n_stations)]], names=["hour_start", "station_id"]
    )
    df = idx.to_frame(index=False)
    scale = df["station_id"].str[2:].astype(int) + 1
    rain = np.where(rng.random(len(hours)) < 0.1, 3.0, 0.0)
    df["precipitation_mm"] = np.repeat(rain, n_stations).astype(np.float32)
    df["temperature_c"] = np.float32(22)
    df["wind_speed_kmh"] = np.float32(10)
    df["relative_humidity"] = np.float32(60)
    df["lat"] = (-34.6 + scale * 0.01).astype(np.float32)
    df["lon"] = np.float32(-58.4)
    df = df.join(M.calendar(df["hour_start"], set()))
    lam = scale * (1.5 + np.sin(2 * np.pi * df["hour"] / 24)) * np.where(rain_mask(df), 0.3, 1)
    df["dep"] = rng.poisson(lam).astype(np.float32)
    df["arr"] = rng.poisson(lam).astype(np.float32)
    df["station_id"] = df["station_id"].astype("category")
    return df


def rain_mask(df: pd.DataFrame) -> np.ndarray:
    return (df["precipitation_mm"] > 0).to_numpy()


def build_daily(out: Path) -> str:
    """Corre el pipeline diario completo sobre fake_frame y deja los archivos en `out`."""
    cfg = T.DailyConfig(
        duckdb_path=out / "unused.duckdb",
        output_dir=out,
        test_months=1,
        n_estimators=30,
        holidays_csv=Path(__file__).parents[1] / "dbt" / "seeds" / "feriados_ar.csv",
    )
    frame = fake_frame()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(T, "load_frame", lambda cfg, holidays: frame)  # sin DuckDB
        return T.run(cfg)


@pytest.fixture(scope="module")
def daily_dir(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("daily")
    assert "próximos días" in build_daily(out)
    return out


def test_daily_outputs(daily_dir):
    names = {p.name for p in daily_dir.iterdir()}
    assert {"daily_dep.json", "daily_arr.json", "daily_meta.json", "daily_metrics.md"} <= names
    bt = pd.read_csv(daily_dir / "daily_backtest.csv")
    assert set(bt["model"]) == {"xgboost", "promedio_historico"}


def test_daily_predict(daily_dir):
    model = M.DailyModel.load(daily_dir)
    hours = pd.date_range("2026-12-12", periods=48, freq="h", tz="UTC")
    weather = pd.DataFrame(
        {
            "hour_start": hours,
            "temperature_c": 22.0,
            "precipitation_mm": 0.0,
            "wind_speed_kmh": 10.0,
            "relative_humidity": 60.0,
        }
    )
    pred = model.predict(weather)
    assert len(pred) == 4 * 48
    assert (pred[["dep", "arr"]] >= 0).all().all()
    # La estación más grande pronostica más que la más chica.
    by_station = pred.groupby("station_id", observed=True)["dep"].sum()
    assert by_station["st3"] > by_station["st0"]
    # Con lluvia se pronostica menos.
    wet = model.predict(weather.assign(precipitation_mm=5.0))
    assert wet["dep"].sum() < pred["dep"].sum()
