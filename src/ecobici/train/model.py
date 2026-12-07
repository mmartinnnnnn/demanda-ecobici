"""Modelo empaquetado para MLflow (pyfunc) y para la API.

Recibe filas con el esquema de marts.fct_demand_features y devuelve, por fila, las
salidas y llegadas pronosticadas para t+1, t+2 y t+3.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import mlflow.pyfunc
import numpy as np
import pandas as pd
import xgboost as xgb

from ecobici.train import data as D


class DemandPredictor:
    """Carga el bundle (boosters + promedios históricos) y predice. Sin dependencia de MLflow."""

    def __init__(self, bundle_dir: Path, holidays: set | None = None) -> None:
        self.bundle_dir = Path(bundle_dir)
        self.manifest = json.loads((self.bundle_dir / "manifest.json").read_text())
        self.features: list[str] = self.manifest["features"]
        self.categories: list[str] = self.manifest["station_categories"]
        if holidays is None:
            holidays = {date.fromisoformat(d) for d in self.manifest.get("holidays", [])}
        self.holidays = holidays
        self.boosters: dict[str, xgb.Booster] = {}
        self.hist: dict[str, pd.DataFrame] = {}
        for key in self.manifest["models"]:
            b = xgb.Booster()
            b.load_model(self.bundle_dir / f"{key}.json")
            self.boosters[key] = b
            self.hist[key] = pd.read_parquet(self.bundle_dir / f"{key}_hist_avg.parquet")

    def predict(self, mart_rows: pd.DataFrame) -> pd.DataFrame:
        df = mart_rows.copy()
        df["origin_hour"] = pd.to_datetime(df["origin_hour"], utc=True)
        out = pd.DataFrame({"station_id": df["station_id"], "origin_hour": df["origin_hour"]})
        for key, booster in self.boosters.items():
            kind, h = key.split("_h")
            h = int(h)
            for t in D.HORIZONS:
                col = f"target_{kind}_h{t}"
                if col not in df:
                    df[col] = np.nan
            frame = D.horizon_frame(df, kind, h, self.holidays)
            hist = self.hist[key]
            # Estaciones que el modelo no conoce quedan como categoría faltante (NaN).
            frame["station_id"] = pd.Categorical(
                frame["station_id"].astype(str), categories=self.categories
            )
            hist = hist.assign(
                station_id=pd.Categorical(
                    hist["station_id"].astype(str), categories=self.categories
                )
            )
            frame["hist_avg"] = D.apply_hist_avg(frame, hist)
            for c in self.features:
                if c != "station_id":
                    frame[c] = frame[c].astype(np.float32)
            dm = xgb.DMatrix(frame[self.features], enable_categorical=True)
            pred = booster.predict(
                dm, iteration_range=(0, self.manifest["models"][key]["best_iteration"] + 1)
            )
            out[f"pred_{kind}_h{h}"] = pred
        return out


class DemandModel(mlflow.pyfunc.PythonModel):
    def load_context(self, context) -> None:
        self.predictor = DemandPredictor(Path(context.artifacts["bundle"]))

    def predict(self, context, model_input: pd.DataFrame, params=None) -> pd.DataFrame:
        return self.predictor.predict(model_input)
