"""Tests del entrenamiento sobre un mart sintético chico (sin DuckDB ni Postgres)."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("xgboost")
pytest.importorskip("mlflow")

from ecobici.train import data as D  # noqa: E402
from ecobici.train import train as T  # noqa: E402
from ecobici.train.model import DemandPredictor  # noqa: E402


def fake_mart(n_stations: int = 4, days: int = 75, seed: int = 0) -> pd.DataFrame:
    """Mart con el esquema real: demanda con patrón horario por estación más ruido Poisson."""
    rng = np.random.default_rng(seed)
    hours = pd.date_range("2025-01-01", periods=days * 24, freq="h", tz="UTC")
    stations = [f"st{i}" for i in range(n_stations)]
    idx = pd.MultiIndex.from_product([hours, stations], names=["origin_hour", "station_id"])
    df = idx.to_frame(index=False)
    local = df["origin_hour"].dt.tz_convert(D.BA_TZ)
    scale = df["station_id"].str[2:].astype(int) + 1
    df = df.assign(
        lat=-34.6 + scale * 0.01,
        lon=-58.4,
        hour_of_day=local.dt.hour,
        day_of_week=local.dt.day_of_week,
        month=local.dt.month,
        is_weekend=(local.dt.day_of_week >= 5).astype(int),
        is_holiday=0,
    )
    for c in D.MART_COLUMNS:
        if c not in df:
            df[c] = 0.0
    # Demanda real por hora; las features se derivan con shifts por estación.
    lam = scale * (1.5 + np.sin(2 * np.pi * df["hour_of_day"] / 24))
    for kind in D.KINDS:
        df[f"{kind}_now"] = rng.poisson(lam)
    df = df.sort_values(["station_id", "origin_hour"]).reset_index(drop=True)
    g = df.groupby("station_id")
    for kind in D.KINDS:
        s = g[f"{kind}_now"]
        for lag in range(3):
            df[f"{kind}_lag{lag}"] = s.shift(lag)
        for h in D.HORIZONS:
            df[f"target_{kind}_h{h}"] = s.shift(-h)
            df[f"{kind}_1d_h{h}"] = s.shift(24 - h)
            df[f"{kind}_1w_h{h}"] = s.shift(168 - h)
    df = df.dropna(subset=D.MART_COLUMNS).reset_index(drop=True)
    df = df[D.MART_COLUMNS].sort_values(["origin_hour", "station_id"]).reset_index(drop=True)
    df["station_id"] = df["station_id"].astype("category")
    for c in df.columns:
        if c not in ("station_id", "origin_hour"):
            df[c] = df[c].astype(np.float32)
    return df


@pytest.fixture(scope="module")
def mart() -> pd.DataFrame:
    return fake_mart()


def small_cfg(tmp_path) -> T.TrainConfig:
    return T.TrainConfig(
        duckdb_path=tmp_path / "x.duckdb",
        output_dir=tmp_path / "artifacts",
        test_months=1,
        n_estimators=40,
        max_depth=4,
        early_stopping_rounds=10,
    )


def test_horizon_frame_uses_columns_of_that_horizon(mart):
    f = D.horizon_frame(mart, "arr", 2, set())
    assert list(f["y"]) == list(mart["target_arr_h2"])
    assert list(f["dep_same_hour_1w"]) == list(mart["dep_1w_h2"])
    # Hora objetivo: origen + 2 h en hora de Buenos Aires (UTC-3).
    first = mart["origin_hour"].iloc[0]
    assert f["target_hour"].iloc[0] == (first.hour + 2 - 3) % 24


def test_target_calendar_marks_holidays():
    origin = pd.Series(pd.to_datetime(["2025-05-01 01:00"], utc=True))  # 22 h del 30/4 local
    _, day_type = D.target_calendar(origin, 1, {date(2025, 5, 1)})
    assert day_type.iloc[0] == 0  # 23 h del 30/4: día hábil
    _, day_type = D.target_calendar(origin, 2, {date(2025, 5, 1)})
    assert day_type.iloc[0] == 2  # 00 h del 1/5: feriado


def test_hist_avg_falls_back_to_station_mean():
    train = pd.DataFrame(
        {
            "station_id": pd.Categorical(["a", "a", "b"]),
            "target_day_type": [0, 0, 0],
            "target_hour": [8, 9, 8],
            "y": [2.0, 4.0, 10.0],
        }
    )
    table = D.fit_hist_avg(train)
    test = pd.DataFrame(
        {
            "station_id": pd.Categorical(["a", "a", "c"], categories=["a", "b", "c"]),
            "target_day_type": [0, 1, 0],
            "target_hour": [8, 8, 8],
        }
    )
    assert list(D.apply_hist_avg(test, table)) == [2.0, 3.0, 0.0]


def test_month_starts_returns_last_complete_months(mart):
    starts = T.month_starts(mart["origin_hour"], 1)
    assert len(starts) == 1
    assert starts[0] > mart["origin_hour"].min()


def test_backtest_beats_naive_baselines_and_bundle_roundtrip(mart, tmp_path):
    cfg = small_cfg(tmp_path)
    results = T.evaluate(cfg, mart, set())
    summary = T.summarize(results)
    mae = summary.set_index(["kind", "h", "model"])["mae"]
    for kind in D.KINDS:
        for h in D.HORIZONS:
            assert mae[(kind, h, "xgboost")] < mae[(kind, h, "persistencia")]
            assert mae[(kind, h, "xgboost")] < mae[(kind, h, "misma_hora_semana_pasada")]

    report = T.markdown_report(summary, results)
    assert "| Salidas | 1 h |" in report

    rounds = T.backtest_rounds(results)
    assert set(rounds) == {f"{k}_h{h}" for k in D.KINDS for h in D.HORIZONS}

    bundle = tmp_path / "model"
    manifest = T.train_final(cfg, mart, set(), bundle, rounds)
    assert manifest["station_categories"] == ["st0", "st1", "st2", "st3"]

    # La API recibe filas del mart sin targets y con station_id como texto.
    rows = mart.tail(8).drop(columns=[c for c in mart if c.startswith("target_")])
    rows = rows.assign(station_id=rows["station_id"].astype(str))
    pred = DemandPredictor(bundle).predict(rows)
    cols = [f"pred_{k}_h{h}" for k in D.KINDS for h in D.HORIZONS]
    assert list(pred.columns) == ["station_id", "origin_hour", *cols]
    assert (pred[cols] > 0).all().all()
    # Más demanda en la estación más grande.
    by_station = pred.groupby("station_id")["pred_dep_h1"].mean()
    assert by_station["st3"] > by_station["st0"]


def test_month_starts_counts_month_ending_at_last_hour():
    # Datos hasta las 23 h (local) del 31/3: marzo está completo.
    hours = pd.Series(pd.date_range("2025-01-01 03:00", "2025-04-01 02:00", freq="h", tz="UTC"))
    starts = T.month_starts(hours, 2)
    assert [s.tz_convert(D.BA_TZ).month for s in starts] == [2, 3]


def test_training_rows_keeps_recent_window_and_caps_rows(mart, tmp_path):
    cfg = small_cfg(tmp_path)
    cfg.train_months, cfg.max_train_rows = 1, 500
    rows = T._training_rows(cfg, mart)
    assert len(rows) == 500
    assert rows["origin_hour"].min() > mart["origin_hour"].max() - pd.DateOffset(months=1)
