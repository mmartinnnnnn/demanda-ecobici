"""Entrenamiento y backtest del modelo por día y hora (ver ecobici.daily.model).

Backtest: los últimos N meses completos son folds. Cada fold entrena con lo anterior a su
primer día y predice el mes entero usando el nivel de cada estación medido antes del
corte, como pasaría en producción (de 1 a ~30 días después del último dato).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import xgboost as xgb

from ecobici.daily import model as M
from ecobici.train.train import load_holidays, metrics, month_starts

log = logging.getLogger(__name__)

NAMES = {"dep": "Salidas", "arr": "Llegadas"}


@dataclass
class DailyConfig:
    duckdb_path: Path
    output_dir: Path = Path("artifacts/dashboard")
    test_months: int = 3
    train_months: int = 12
    max_train_rows: int = 1_500_000
    n_estimators: int = 400
    learning_rate: float = 0.1
    max_depth: int = 8
    early_stopping_rounds: int = 30
    seed: int = 42
    holidays_csv: Path = Path("dbt/seeds/feriados_ar.csv")
    station_batch: int = 40

    def params(self) -> dict:
        return {
            "objective": "count:poisson",
            "tree_method": "hist",
            "learning_rate": self.learning_rate,
            "max_depth": self.max_depth,
            "min_child_weight": 5.0,
            "subsample": 0.8,
            "colsample_bytree": 0.8,
            "max_bin": 128,
            "max_cat_to_onehot": 1,
            "eval_metric": "poisson-nloglik",
            "seed": self.seed,
            "nthread": -1,
        }


def load_frame(cfg: DailyConfig, holidays: set) -> pd.DataFrame:
    """Grilla estación × hora con salidas, llegadas, clima, calendario y coordenadas."""
    parts = []
    with duckdb.connect(str(cfg.duckdb_path), read_only=True) as con:
        con.execute("SET TimeZone = 'UTC'")
        con.execute("SET memory_limit = '5GB'")
        con.execute("SET preserve_insertion_order = false")
        stations = con.execute(
            "SELECT station_id::VARCHAR AS station_id, lat, lon FROM raw_data.station_information"
        ).df()
        ids = [
            r[0]
            for r in con.execute(
                "SELECT DISTINCT station_id::VARCHAR FROM raw_data.trips_hourly ORDER BY 1"
            ).fetchall()
        ]
        # De a grupos de estaciones (la vista raw filtra por la variable, ver export.py).
        for i in range(0, len(ids), cfg.station_batch):
            con.execute("SET VARIABLE stations = ?::VARCHAR[]", [ids[i : i + cfg.station_batch]])
            parts.append(
                con.execute(
                    """
                    SELECT station_id::VARCHAR AS station_id, hour_start,
                           departures::FLOAT AS dep, arrivals::FLOAT AS arr
                    FROM intermediate.int_station_hours
                    """
                ).df()
            )
        con.execute("RESET VARIABLE stations")
        weather = con.execute(
            f"SELECT hour_start, {', '.join(M.WEATHER)} FROM staging.stg_weather"
        ).df()
    frame = pd.concat(parts, ignore_index=True)
    frame["hour_start"] = pd.to_datetime(frame["hour_start"], utc=True)
    weather["hour_start"] = pd.to_datetime(weather["hour_start"], utc=True)
    frame = frame.merge(weather, on="hour_start", how="left").merge(
        stations, on="station_id", how="left"
    )
    frame = frame.join(M.calendar(frame["hour_start"], holidays))
    frame["station_id"] = frame["station_id"].astype("category")
    for c in [*M.WEATHER, "lat", "lon"]:
        frame[c] = frame[c].astype(np.float32)
    return frame.sort_values(["hour_start", "station_id"], ignore_index=True)


def _training_rows(cfg: DailyConfig, past: pd.DataFrame) -> pd.DataFrame:
    since = past["hour_start"].max() - pd.DateOffset(months=cfg.train_months)
    rows = past[past["hour_start"] > since]
    if len(rows) > cfg.max_train_rows:
        rows = rows.sample(cfg.max_train_rows, random_state=cfg.seed)
    return rows


def _fit(cfg: DailyConfig, x: pd.DataFrame, y: np.ndarray, hours: pd.Series, rounds=None):
    if rounds:
        return xgb.train(
            cfg.params(), xgb.DMatrix(x, label=y, enable_categorical=True), num_boost_round=rounds
        )
    val = (hours >= hours.max() - pd.Timedelta(days=14)).to_numpy()
    dtrain = xgb.DMatrix(x[~val], label=y[~val], enable_categorical=True)
    dval = xgb.DMatrix(x[val], label=y[val], enable_categorical=True)
    return xgb.train(
        cfg.params(),
        dtrain,
        num_boost_round=cfg.n_estimators,
        evals=[(dval, "val")],
        early_stopping_rounds=cfg.early_stopping_rounds,
        verbose_eval=False,
    )


def evaluate(cfg: DailyConfig, frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Backtest. Devuelve métricas por fold y modelo, y MAE por días desde el corte."""
    categories = [str(c) for c in frame["station_id"].cat.categories]
    levels_by_date = M.rolling_level(frame)
    rows, by_day = [], []
    folds = month_starts(frame["hour_start"], cfg.test_months)
    last_end = frame["hour_start"].max() + pd.Timedelta(hours=1)
    for i, start in enumerate(folds):
        t0 = time.time()
        end = folds[i + 1] if i + 1 < len(folds) else last_end
        label = start.tz_convert(M.TZ).strftime("%Y-%m")
        past = frame[frame["hour_start"] < start]
        test = frame[(frame["hour_start"] >= start) & (frame["hour_start"] < end)]
        hist = M.fit_hist(past)
        level_test = M.station_level(past, start)
        train = _training_rows(cfg, past)
        days_ahead = ((test["hour_start"] - start).dt.total_seconds() // 86400 + 1).to_numpy()
        for k in M.KINDS:
            x_train = M.assemble(train, k, hist, levels_by_date, True, categories)
            booster = _fit(cfg, x_train, train[k].to_numpy(), train["hour_start"])
            x_test = M.assemble(test, k, hist, level_test, False, categories)
            y = test[k].to_numpy()
            preds = {
                "xgboost": booster.predict(
                    xgb.DMatrix(x_test, enable_categorical=True),
                    iteration_range=(0, booster.best_iteration + 1),
                ),
                "promedio_historico": x_test["hist"].fillna(0).to_numpy(),
            }
            for name, p in preds.items():
                rows.append(
                    {"fold": label, "kind": k, "model": name, "n": len(y)}
                    | metrics(y, p)
                    | {"rounds": booster.best_iteration + 1 if name == "xgboost" else None}
                )
                err = pd.DataFrame({"days_ahead": days_ahead, "abs_err": np.abs(p - y)})
                by_day.append(
                    err.groupby("days_ahead")["abs_err"]
                    .mean()
                    .rename("mae")
                    .reset_index()
                    .assign(fold=label, kind=k, model=name)
                )
            log.info(
                "diario fold %s %s: XGB MAE %.3f vs prom. hist. %.3f (%.0fs)",
                label,
                k,
                rows[-2]["mae"],
                rows[-1]["mae"],
                time.time() - t0,
            )
    return pd.DataFrame(rows), pd.concat(by_day, ignore_index=True)


def report(results: pd.DataFrame) -> str:
    s = results.groupby(["kind", "model"])["mae"].mean().unstack()
    folds = ", ".join(sorted(results["fold"].unique()))
    lines = [
        "## Modelo por día y hora (próximos días)",
        "",
        f"Backtest con folds mensuales ({folds}): cada mes se predice entero con datos hasta "
        "el día anterior a su comienzo (de 1 a 31 días de anticipación). MAE en bicis por "
        "estación y hora.",
        "",
        "| Target | Promedio histórico | XGBoost | Mejora |",
        "|---|---|---|---|",
    ]
    for k in ("dep", "arr"):
        hist, model = s.loc[k, "promedio_historico"], s.loc[k, "xgboost"]
        lines.append(f"| {NAMES[k]} | {hist:.3f} | **{model:.3f}** | {1 - model / hist:+.1%} |")
    return "\n".join(lines) + "\n"


def train_final(cfg: DailyConfig, frame: pd.DataFrame, rounds: dict, holidays: set) -> M.DailyModel:
    categories = [str(c) for c in frame["station_id"].cat.categories]
    hist = M.fit_hist(frame)
    train = _training_rows(cfg, frame)
    levels_by_date = M.rolling_level(frame)
    boosters = {}
    for k in M.KINDS:
        x = M.assemble(train, k, hist, levels_by_date, True, categories)
        boosters[k] = _fit(cfg, x, train[k].to_numpy(), train["hour_start"], rounds[k])
    last = frame["hour_start"].max() + pd.Timedelta(hours=1)
    stations = (
        frame.groupby("station_id", observed=True)[["lat", "lon"]]
        .first()
        .reset_index()
        .assign(station_id=lambda d: d["station_id"].astype(str))
    )
    meta = {
        "trained_until": str(frame["hour_start"].max()),
        "station_categories": categories,
        "holidays": sorted(str(d) for d in holidays),
        "rounds": rounds,
        "level_days": M.LEVEL_DAYS,
    }
    return M.DailyModel(boosters, hist, M.station_level(frame, last), stations, meta)


def run(cfg: DailyConfig) -> str:
    t0 = time.time()
    holidays = load_holidays(cfg.holidays_csv)
    frame = load_frame(cfg, holidays)
    log.info("diario: %d filas, %d estaciones", len(frame), frame["station_id"].nunique())
    results, by_day = evaluate(cfg, frame)
    rounds = {
        k: max(
            1,
            round(
                results[(results["kind"] == k) & (results["model"] == "xgboost")]["rounds"].mean()
            ),
        )
        for k in M.KINDS
    }
    model = train_final(cfg, frame, rounds, holidays)
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    model.save(cfg.output_dir)
    results.to_csv(cfg.output_dir / "daily_backtest.csv", index=False)
    by_day.groupby(["kind", "model", "days_ahead"])["mae"].mean().reset_index().to_csv(
        cfg.output_dir / "daily_backtest_by_day.csv", index=False
    )
    text = report(results)
    (cfg.output_dir / "daily_metrics.md").write_text(text, encoding="utf-8")
    log.info("diario listo en %.1f min", (time.time() - t0) / 60)
    return text
