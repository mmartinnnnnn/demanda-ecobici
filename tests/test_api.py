"""Tests de la API con un bundle entrenado sobre datos sintéticos y un DuckDB chico.

En el DuckDB de prueba el mart es una tabla (no la cadena de vistas dbt): las variables
de sesión que fija FeatureStore no la afectan. El camino completo con dbt lo prueba el CI.
"""

from __future__ import annotations

import duckdb
import pandas as pd
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("xgboost")

from fastapi.testclient import TestClient  # noqa: E402
from test_train import fake_mart, small_cfg  # noqa: E402

from ecobici.api.app import create_app  # noqa: E402
from ecobici.train import train as T  # noqa: E402


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("api")
    mart = fake_mart(days=60)
    cfg = small_cfg(tmp)
    T.train_final(
        cfg,
        mart,
        set(),
        tmp / "model",
        {f"{k}_h{h}": 20 for k in "dep arr".split() for h in (1, 2, 3)},
    )

    db = tmp / "ecobici.duckdb"
    table = mart.assign(station_id=mart["station_id"].astype(str), has_full_history=True)
    # La última hora no tiene targets, como pasa con los datos más recientes.
    last = table["origin_hour"].max()
    for c in [c for c in table if c.startswith("target_")]:
        table.loc[table["origin_hour"] == last, c] = None
    hours = table[["station_id", "origin_hour"]].rename(columns={"origin_hour": "hour_start"})
    stations = pd.DataFrame(
        {
            "station_id": ["st0", "st1", "st2", "st3"],
            "name": list("ABCD"),
            "lat": -34.6,
            "lon": -58.4,
        }
    )
    with duckdb.connect(str(db)) as con:
        con.execute("SET TimeZone = 'UTC'")
        for schema in ("marts", "raw_data"):
            con.execute(f"CREATE SCHEMA {schema}")
        for name, df in [
            ("marts.fct_demand_features", table),
            ("raw_data.trips_hourly", hours),
            ("raw_data.station_information", stations),
        ]:
            con.register("df_view", df)
            con.execute(f"CREATE TABLE {name} AS SELECT * FROM df_view")
            con.unregister("df_view")

    with TestClient(create_app(tmp / "model", db)) as c:
        c.mart = mart
        yield c


def test_health_and_stations(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert len(body["models"]) == 6
    stations = client.get("/stations").json()
    assert [s["station_id"] for s in stations] == ["st0", "st1", "st2", "st3"]


def test_forecast_latest_hour_has_no_actuals(client):
    r = client.get("/forecast")
    assert r.status_code == 200
    body = r.json()
    assert len(body["stations"]) == 4
    h = body["stations"][0]["horizons"]
    assert [x["hours_ahead"] for x in h] == [1, 2, 3]
    assert all(x["departures"] > 0 and x["arrivals"] > 0 for x in h)
    assert all(x["actual_departures"] is None for x in h)


def test_forecast_station_past_hour_includes_actuals(client):
    t = client.mart["origin_hour"].max() - pd.Timedelta(days=2)
    r = client.get("/forecast/st2", params={"hour": t.isoformat()})
    assert r.status_code == 200
    body = r.json()
    assert body["station_id"] == "st2"
    row = client.mart[(client.mart["origin_hour"] == t) & (client.mart["station_id"] == "st2")]
    assert body["horizons"][0]["actual_departures"] == float(row["target_dep_h1"].iloc[0])
    assert pd.Timestamp(body["horizons"][2]["target_hour"]) == t + pd.Timedelta(hours=3)


def test_forecast_errors(client):
    assert client.get("/forecast/no-existe").status_code == 404
    assert client.get("/forecast", params={"hour": "2001-01-01T00:00:00Z"}).status_code == 404
    assert client.get("/forecast", params={"hour": "no-es-una-fecha"}).status_code == 422
