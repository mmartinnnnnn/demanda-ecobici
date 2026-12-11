"""El dashboard arranca y dibuja las tres pestañas con datos de un backtest sintético."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

pytest.importorskip("streamlit")
pytest.importorskip("xgboost")

from streamlit.testing.v1 import AppTest  # noqa: E402
from test_train import fake_mart, small_cfg  # noqa: E402

from ecobici.train import train as T  # noqa: E402

APP = Path(__file__).parents[1] / "dashboard" / "streamlit_app.py"


@pytest.fixture(scope="module")
def dashboard_dir(tmp_path_factory) -> Path:
    tmp = tmp_path_factory.mktemp("dash")
    mart = fake_mart()
    cfg = small_cfg(tmp)
    last: list[pd.DataFrame] = []
    results = T.evaluate(cfg, mart, set(), last)
    out = tmp / "dashboard"
    T.export_dashboard(out, results, T.summarize(results), last, mart)
    pd.DataFrame(
        {
            "station_id": [f"st{i}" for i in range(4)],
            "name": list("ABCD"),
            "lat": -34.6,
            "lon": -58.4,
        }
    ).to_csv(out / "stations.csv", index=False)
    return out


def test_export_dashboard_files(dashboard_dir):
    names = {p.name for p in dashboard_dir.iterdir()}
    assert {"predictions.parquet", "backtest_summary.csv", "meta.json", "stations.csv"} <= names
    preds = pd.read_parquet(dashboard_dir / "predictions.parquet")
    assert set(preds["kind"]) == {"dep", "arr"} and set(preds["h"]) == {1, 2, 3}
    assert json.loads((dashboard_dir / "meta.json").read_text())["stations"] == 4


def test_app_renders(dashboard_dir, monkeypatch):
    monkeypatch.setenv("DASHBOARD_DATA", str(dashboard_dir))
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    assert not at.exception, at.exception
    assert not at.error
    assert [t.label for t in at.tabs] == ["Resultados", "Mapa", "Por estación"]
    assert len(at.metric) >= 4
    # Cambiar de estación y de horizonte no rompe nada.
    at.selectbox[0].select("st0").run()
    at.radio(key="st_h").set_value(3).run()
    assert not at.exception, at.exception
