"""Wrapper pyfunc de MLflow sobre DemandPredictor (aparte, así la API no depende de MLflow)."""

from __future__ import annotations

from pathlib import Path

import mlflow.pyfunc
import pandas as pd

from ecobici.train.model import DemandPredictor


class DemandModel(mlflow.pyfunc.PythonModel):
    def load_context(self, context) -> None:
        self.predictor = DemandPredictor(Path(context.artifacts["bundle"]))

    def predict(self, context, model_input: pd.DataFrame, params=None) -> pd.DataFrame:
        return self.predictor.predict(model_input)
