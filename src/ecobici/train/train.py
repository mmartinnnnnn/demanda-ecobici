"""Entrenamiento con validación temporal y registro en MLflow.

Para cada tipo (salidas, llegadas) y horizonte (1, 2, 3 h):

1. Validación temporal "expanding window": los últimos N meses completos son folds de
   test; cada fold entrena con todo lo anterior a su primer día. Nunca se entrena con
   datos posteriores a los que se evalúan.
2. Baselines: persistencia (lo que pasó en la última hora), misma hora la semana pasada y
   promedio histórico por estación × tipo de día × hora.
3. XGBoost (objetivo Poisson, porque el target es un conteo) con early stopping sobre las
   últimas dos semanas del período de entrenamiento.
4. Modelo final entrenado con todos los datos y registrado en MLflow.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import mlflow
import numpy as np
import pandas as pd
import xgboost as xgb

from ecobici.train import data as D

log = logging.getLogger(__name__)

MODEL_NAME = "ecobici-demanda"


@dataclass
class TrainConfig:
    duckdb_path: Path
    output_dir: Path = Path("artifacts")
    test_months: int = 3
    # El XGBoost entrena con los últimos `train_months` meses, submuestreados a
    # `max_train_rows` filas, para entrar en el tiempo de un runner gratis. El promedio
    # histórico (baseline y feature) usa toda la historia.
    train_months: int | None = 12
    max_train_rows: int | None = 1_500_000
    n_estimators: int = 400
    learning_rate: float = 0.1
    max_depth: int = 8
    max_bin: int = 128
    min_child_weight: float = 5.0
    subsample: float = 0.8
    colsample_bytree: float = 0.8
    early_stopping_rounds: int = 30
    seed: int = 42
    holidays_csv: Path = Path("dbt/seeds/feriados_ar.csv")
    kinds: tuple[str, ...] = D.KINDS
    horizons: tuple[int, ...] = D.HORIZONS
    extra: dict = field(default_factory=dict)

    def xgb_params(self) -> dict:
        return {
            "objective": "count:poisson",
            "tree_method": "hist",
            "learning_rate": self.learning_rate,
            "max_depth": self.max_depth,
            "max_bin": self.max_bin,
            "min_child_weight": self.min_child_weight,
            "subsample": self.subsample,
            "colsample_bytree": self.colsample_bytree,
            "max_cat_to_onehot": 1,
            # Early stopping con la misma pérdida que se optimiza (el MAE premia predecir de menos).
            "eval_metric": "poisson-nloglik",
            "seed": self.seed,
            "nthread": -1,
        }


def load_holidays(path: Path) -> set:
    if not path.exists():
        log.warning("no encontré %s: los feriados no se usan en el calendario objetivo", path)
        return set()
    return set(pd.read_csv(path, parse_dates=["fecha"])["fecha"].dt.date)


def metrics(y: np.ndarray, pred: np.ndarray) -> dict[str, float]:
    err = pred - y
    return {"mae": float(np.mean(np.abs(err))), "rmse": float(np.sqrt(np.mean(err**2)))}


def month_starts(origin: pd.Series, n: int) -> list[pd.Timestamp]:
    """Inicio (UTC) de los últimos n meses completos presentes en los datos."""
    end = origin.max() + pd.Timedelta(hours=1)  # fin (exclusivo) de la última hora
    local = origin.dt.tz_convert(D.BA_TZ).dt.tz_localize(None)
    months = sorted(local.dt.to_period("M").unique())
    complete = [m for m in months if (m + 1).start_time.tz_localize(D.BA_TZ) <= end]
    chosen = complete[-n:]
    return [m.start_time.tz_localize(D.BA_TZ).tz_convert("UTC") for m in chosen]


def _fit(cfg: TrainConfig, train: pd.DataFrame, features: list[str]) -> xgb.Booster:
    cutoff = train["origin_hour"].max() - pd.Timedelta(days=14)
    fit_part, val_part = train[train["origin_hour"] < cutoff], train[train["origin_hour"] >= cutoff]
    dtrain = xgb.DMatrix(fit_part[features], label=fit_part["y"], enable_categorical=True)
    dval = xgb.DMatrix(val_part[features], label=val_part["y"], enable_categorical=True)
    return xgb.train(
        cfg.xgb_params(),
        dtrain,
        num_boost_round=cfg.n_estimators,
        evals=[(dval, "val")],
        early_stopping_rounds=cfg.early_stopping_rounds,
        verbose_eval=False,
    )


def _training_rows(cfg: TrainConfig, frame: pd.DataFrame) -> pd.DataFrame:
    """Ventana de los últimos `train_months` meses, submuestreada a `max_train_rows`."""
    if cfg.train_months:
        since = frame["origin_hour"].max() - pd.DateOffset(months=cfg.train_months)
        frame = frame[frame["origin_hour"] > since]
    if cfg.max_train_rows and len(frame) > cfg.max_train_rows:
        frame = frame.sample(cfg.max_train_rows, random_state=cfg.seed)
    return frame


def _predict(booster: xgb.Booster, frame: pd.DataFrame, features: list[str]) -> np.ndarray:
    dm = xgb.DMatrix(frame[features], enable_categorical=True)
    return booster.predict(dm, iteration_range=(0, booster.best_iteration + 1))


def evaluate(
    cfg: TrainConfig,
    df: pd.DataFrame,
    holidays: set,
    last_fold_predictions: list[pd.DataFrame] | None = None,
) -> pd.DataFrame:
    """Backtest por folds. Devuelve una fila por (fold, tipo, horizonte, modelo).

    Si se pasa `last_fold_predictions`, agrega ahí las predicciones del último fold por
    estación y hora objetivo (real, XGBoost y promedio histórico), para el dashboard.
    """
    features = D.model_features()
    rows = []
    folds = month_starts(df["origin_hour"], cfg.test_months)
    if not folds:
        raise ValueError(
            "no hay ningún mes completo para validar: hacen falta más datos o menos --test-months"
        )
    last_end = df["origin_hour"].max() + pd.Timedelta(hours=1)
    for kind in cfg.kinds:
        for h in cfg.horizons:
            frame = D.horizon_frame(df, kind, h, holidays)
            for i, start in enumerate(folds):
                t0 = time.time()
                end = folds[i + 1] if i + 1 < len(folds) else last_end
                label = start.tz_convert(D.BA_TZ).strftime("%Y-%m")
                # El target de la fila t es t+h: se corta el train h horas antes del fold.
                past = frame[frame["origin_hour"] < start - pd.Timedelta(hours=h)]
                test = frame[(frame["origin_hour"] >= start) & (frame["origin_hour"] < end)]
                hist = D.fit_hist_avg(past)
                train = _training_rows(cfg, past)
                train = train.assign(hist_avg=D.apply_hist_avg(train, hist))
                test = test.assign(hist_avg=D.apply_hist_avg(test, hist))
                booster = _fit(cfg, train, features)
                y = test["y"].to_numpy()
                preds = {
                    "persistencia": test[f"{kind}_lag0"].to_numpy(),
                    "misma_hora_semana_pasada": test[f"{kind}_same_hour_1w"].to_numpy(),
                    "promedio_historico": test["hist_avg"].to_numpy(),
                    "xgboost": _predict(booster, test, features),
                }
                if last_fold_predictions is not None and i == len(folds) - 1:
                    last_fold_predictions.append(
                        pd.DataFrame(
                            {
                                "station_id": test["station_id"].astype(str).to_numpy(),
                                "target_hour": (
                                    test["origin_hour"] + pd.Timedelta(hours=h)
                                ).to_numpy(),
                                "kind": kind,
                                "h": np.int8(h),
                                "actual": y.astype(np.float32),
                                "xgboost": preds["xgboost"].astype(np.float32),
                                "promedio_historico": preds["promedio_historico"].astype(
                                    np.float32
                                ),
                            }
                        )
                    )
                for model, p in preds.items():
                    rows.append(
                        {"fold": label, "kind": kind, "h": h, "model": model, "n": len(y)}
                        | metrics(y, p)
                        | {"rounds": booster.best_iteration + 1 if model == "xgboost" else None}
                    )
                log.info(
                    "fold %s %s h%d: XGB MAE %.3f vs prom. hist. %.3f (%d filas test, %.0fs)",
                    label,
                    kind,
                    h,
                    rows[-1]["mae"],
                    rows[-2]["mae"],
                    len(y),
                    time.time() - t0,
                )
    return pd.DataFrame(rows)


def summarize(results: pd.DataFrame) -> pd.DataFrame:
    """MAE y RMSE promedio de los folds, y mejora del XGBoost contra cada baseline."""
    summary = results.groupby(["kind", "h", "model"])[["mae", "rmse"]].mean().reset_index()
    xgb_mae = summary[summary["model"] == "xgboost"].set_index(["kind", "h"])["mae"]
    summary["mejora_xgb_vs_modelo"] = summary.apply(
        lambda r: 1 - xgb_mae.loc[(r["kind"], r["h"])] / r["mae"] if r["mae"] > 0 else np.nan,
        axis=1,
    )
    return summary


def markdown_report(summary: pd.DataFrame, results: pd.DataFrame) -> str:
    names = {"dep": "Salidas", "arr": "Llegadas"}
    models = ["persistencia", "misma_hora_semana_pasada", "promedio_historico", "xgboost"]
    n_folds = results["fold"].nunique()
    folds = ", ".join(sorted(results["fold"].unique()))
    lines = [
        "## Resultados del backtest",
        "",
        f"Validación temporal con {n_folds} {'fold mensual' if n_folds == 1 else 'folds mensuales'}"
        f" ({folds}): cada mes se predice con un modelo entrenado solo con datos anteriores. "
        "MAE en bicis por estación y hora (promedio de los folds; en negrita, el mejor).",
        "",
        "| Target | Horizonte | Persistencia | Misma hora sem. pasada | Promedio histórico "
        "| XGBoost | Mejora vs prom. hist. |",
        "|---|---|---|---|---|---|---|",
    ]
    for (kind, h), g in summary.groupby(["kind", "h"]):
        m = g.set_index("model")
        best = m.loc[models, "mae"].idxmin()
        cells = [
            f"**{m.loc[x, 'mae']:.3f}**" if x == best else f"{m.loc[x, 'mae']:.3f}" for x in models
        ]
        lines.append(
            f"| {names[kind]} | {h} h | {' | '.join(cells)} | "
            f"{m.loc['promedio_historico', 'mejora_xgb_vs_modelo']:+.1%} |"
        )
    return "\n".join(lines) + "\n"


def export_dashboard(
    out: Path,
    results: pd.DataFrame,
    summary: pd.DataFrame,
    last_fold: list[pd.DataFrame],
    df: pd.DataFrame,
) -> None:
    """Archivos chicos para el dashboard: métricas y predicciones vs. real del último mes."""
    out.mkdir(parents=True, exist_ok=True)
    results.drop(columns=["rounds"], errors="ignore").to_csv(
        out / "backtest_folds.csv", index=False
    )
    summary.to_csv(out / "backtest_summary.csv", index=False)
    if last_fold:
        preds = pd.concat(last_fold, ignore_index=True)
        for c in ("station_id", "kind"):
            preds[c] = preds[c].astype("category")
        for c in ("actual", "xgboost", "promedio_historico"):
            preds[c] = preds[c].round(3)
        preds.to_parquet(out / "predictions.parquet", index=False, compression="zstd")
    meta = {
        "data_from": str(df["origin_hour"].min()),
        "data_until": str(df["origin_hour"].max()),
        "stations": int(df["station_id"].nunique()),
        "rows": len(df),
        "folds": sorted(results["fold"].unique().tolist()),
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


def export_stations(out: Path, duckdb_path: Path) -> None:
    """Nombre y coordenadas de las estaciones, para el mapa del dashboard."""
    import duckdb

    with duckdb.connect(str(duckdb_path), read_only=True) as con:
        stations = con.execute(
            "SELECT station_id::VARCHAR AS station_id, name, lat, lon "
            "FROM raw_data.station_information"
        ).df()
    stations.to_csv(out / "stations.csv", index=False)


def backtest_rounds(results: pd.DataFrame) -> dict[str, int]:
    """Cantidad de árboles para el modelo final: la media de los folds del backtest."""
    xgb_rows = results[results["model"] == "xgboost"]
    means = xgb_rows.groupby(["kind", "h"])["rounds"].mean()
    return {f"{kind}_h{h}": max(1, round(v)) for (kind, h), v in means.items()}


def train_final(
    cfg: TrainConfig,
    df: pd.DataFrame,
    holidays: set,
    out: Path,
    rounds: dict[str, int] | None = None,
) -> dict:
    """Entrena los modelos finales con todos los datos y guarda el bundle en `out`.

    Si se pasan `rounds` (del backtest), se usan sin early stopping: así el último
    tramo de datos también entra al entrenamiento.
    """
    out.mkdir(parents=True, exist_ok=True)
    features = D.model_features()
    manifest = {
        "features": features,
        "models": {},
        "trained_until": str(df["origin_hour"].max()),
        # XGBoost codifica las categorías por posición: la API tiene que usar el mismo orden.
        "station_categories": [str(c) for c in df["station_id"].cat.categories],
        "holidays": sorted(str(d) for d in holidays),
    }
    for kind in cfg.kinds:
        for h in cfg.horizons:
            frame = D.horizon_frame(df, kind, h, holidays)
            hist = D.fit_hist_avg(frame)
            frame = _training_rows(cfg, frame)
            frame = frame.assign(hist_avg=D.apply_hist_avg(frame, hist))
            key = f"{kind}_h{h}"
            if rounds and key in rounds:
                dtrain = xgb.DMatrix(frame[features], label=frame["y"], enable_categorical=True)
                booster = xgb.train(cfg.xgb_params(), dtrain, num_boost_round=rounds[key])
                booster.set_attr(best_iteration=str(rounds[key] - 1))
            else:
                booster = _fit(cfg, frame, features)
            booster.save_model(out / f"{key}.json")
            hist.to_parquet(out / f"{key}_hist_avg.parquet", index=False)
            manifest["models"][key] = {
                "best_iteration": int(booster.best_iteration),
                "importance_gain": {
                    k: round(v, 2)
                    for k, v in sorted(
                        booster.get_score(importance_type="gain").items(),
                        key=lambda kv: -kv[1],
                    )[:15]
                },
            }
            log.info("modelo final %s: %d árboles", key, booster.best_iteration + 1)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
    return manifest


def run(cfg: TrainConfig) -> dict:
    t0 = time.time()
    holidays = load_holidays(cfg.holidays_csv)
    df = D.load_mart(cfg.duckdb_path)
    log.info(
        "mart: %d filas, %d estaciones, %s a %s",
        len(df),
        df["station_id"].nunique(),
        df["origin_hour"].min(),
        df["origin_hour"].max(),
    )
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    mlflow.set_experiment("ecobici-demanda")
    with mlflow.start_run(run_name="backtest-y-modelo-final") as run_:
        params = {k: str(v) for k, v in asdict(cfg).items() if k not in ("extra",)}
        mlflow.log_params(params | {"rows": len(df), "stations": df["station_id"].nunique()})

        last_fold: list[pd.DataFrame] = []
        results = evaluate(cfg, df, holidays, last_fold)
        summary = summarize(results)
        export_dashboard(cfg.output_dir / "dashboard", results, summary, last_fold, df)
        export_stations(cfg.output_dir / "dashboard", cfg.duckdb_path)
        results.to_csv(cfg.output_dir / "backtest_folds.csv", index=False)
        summary.to_csv(cfg.output_dir / "backtest_summary.csv", index=False)
        report = markdown_report(summary, results)
        (cfg.output_dir / "metrics.md").write_text(report, encoding="utf-8")
        for r in summary.itertuples():
            mlflow.log_metric(f"{r.kind}_h{r.h}_{r.model}_mae", r.mae)
            mlflow.log_metric(f"{r.kind}_h{r.h}_{r.model}_rmse", r.rmse)
        mlflow.log_artifacts(str(cfg.output_dir), artifact_path="reporte")

        bundle = cfg.output_dir / "model"
        manifest = train_final(cfg, df, holidays, bundle, backtest_rounds(results))
        from ecobici.train.pyfunc import DemandModel

        info = mlflow.pyfunc.log_model(
            name="model",
            python_model=DemandModel(),
            artifacts={"bundle": str(bundle)},
            registered_model_name=MODEL_NAME,
        )
        mlflow.log_metric("train_minutes", (time.time() - t0) / 60)
        log.info("listo en %.1f min; run %s", (time.time() - t0) / 60, run_.info.run_id)
    return {"report": report, "manifest": manifest, "model_uri": info.model_uri}
