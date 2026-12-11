"""API de pronóstico de demanda de Ecobici.

    GET /health                      estado, versión del modelo y rango de datos
    GET /stations                    estaciones (id, nombre, coordenadas)
    GET /forecast?hour=...           salidas y llegadas a 1, 2 y 3 h, todas las estaciones
    GET /forecast/{station_id}       lo mismo para una estación

`hour` es la hora de origen t (ISO 8601; por defecto la última con datos). Si los datos ya
incluyen t+1..t+3, la respuesta trae también lo que pasó de verdad, para comparar.

Configuración por variables de entorno:
    ECOBICI_MODEL_DIR   bundle del modelo (artifacts/model)
    DUCKDB_PATH         archivo DuckDB con el mart (data/ecobici.duckdb)
"""

from __future__ import annotations

import math
import os
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated

import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel

from ecobici.api.features import FeatureStore
from ecobici.train import data as D
from ecobici.train.model import DemandPredictor

HourParam = Annotated[
    datetime | None, Query(description="Hora de origen t (ISO 8601). Por defecto, la última.")
]


class Station(BaseModel):
    station_id: str
    name: str | None
    lat: float | None
    lon: float | None


class Horizon(BaseModel):
    hours_ahead: int
    target_hour: datetime
    departures: float
    arrivals: float
    actual_departures: float | None = None
    actual_arrivals: float | None = None


class StationForecast(BaseModel):
    station_id: str
    origin_hour: datetime
    horizons: list[Horizon]


class Forecast(BaseModel):
    origin_hour: datetime
    stations: list[StationForecast]


class Health(BaseModel):
    status: str
    model_trained_until: str
    models: list[str]
    data_from: datetime
    data_until: datetime


def _num(v) -> float | None:
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)


def create_app(model_dir: Path | None = None, duckdb_path: Path | None = None) -> FastAPI:
    state: dict = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state["model"] = DemandPredictor(
            model_dir or Path(os.environ.get("ECOBICI_MODEL_DIR", "artifacts/model"))
        )
        state["store"] = FeatureStore(
            duckdb_path or Path(os.environ.get("DUCKDB_PATH", "data/ecobici.duckdb"))
        )
        yield
        state.clear()

    app = FastAPI(
        title="Demanda Ecobici",
        description="Pronóstico de salidas y llegadas por estación a 1, 2 y 3 horas.",
        version="1.0",
        lifespan=lifespan,
    )

    def resolve_hour(hour: datetime | None) -> pd.Timestamp:
        first, last = state["store"].hour_range()
        if hour is None:
            return last
        t = pd.Timestamp(hour)
        t = (t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")).floor("h")
        # Hacen falta 7 días de historia para las features.
        if t < first + pd.Timedelta(days=8) or t > last:
            raise HTTPException(
                404,
                f"sin datos para {t.isoformat()}: rango {first.isoformat()} a {last.isoformat()}",
            )
        return t

    def forecast(t: pd.Timestamp, station_id: str | None) -> list[StationForecast]:
        rows = state["store"].rows(t, station_id)
        if rows.empty:
            return []
        pred = state["model"].predict(rows)
        out = []
        for i, r in rows.iterrows():
            horizons = [
                Horizon(
                    hours_ahead=h,
                    target_hour=t + pd.Timedelta(hours=h),
                    departures=round(float(pred.at[i, f"pred_dep_h{h}"]), 3),
                    arrivals=round(float(pred.at[i, f"pred_arr_h{h}"]), 3),
                    actual_departures=_num(r[f"target_dep_h{h}"]),
                    actual_arrivals=_num(r[f"target_arr_h{h}"]),
                )
                for h in D.HORIZONS
            ]
            out.append(
                StationForecast(station_id=r["station_id"], origin_hour=t, horizons=horizons)
            )
        return out

    @app.get("/health", response_model=Health)
    def health() -> Health:
        first, last = state["store"].hour_range()
        return Health(
            status="ok",
            model_trained_until=state["model"].manifest["trained_until"],
            models=sorted(state["model"].boosters),
            data_from=first,
            data_until=last,
        )

    @app.get("/stations", response_model=list[Station])
    def stations() -> list[Station]:
        df = state["store"].stations()
        return [
            Station(station_id=r.station_id, name=r.name, lat=_num(r.lat), lon=_num(r.lon))
            for r in df.itertuples()
        ]

    @app.get("/forecast", response_model=Forecast)
    def forecast_all(
        hour: HourParam = None,
    ):
        t = resolve_hour(hour)
        return Forecast(origin_hour=t, stations=forecast(t, None))

    @app.get("/forecast/{station_id}", response_model=StationForecast)
    def forecast_station(
        station_id: str,
        hour: HourParam = None,
    ):
        t = resolve_hour(hour)
        result = forecast(t, station_id)
        if not result:
            raise HTTPException(404, f"sin datos de la estación {station_id} para {t.isoformat()}")
        return result[0]

    return app


app = create_app()
