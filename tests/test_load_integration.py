"""Tests contra un Postgres real. Se saltean si no está ECOBICI_TEST_DB_DSN.

Ejemplo:
    docker compose up -d postgres
    ECOBICI_TEST_DB_DSN=postgresql://ecobici:<pass>@localhost:5432/ecobici pytest -m integration
"""

from __future__ import annotations

import os
from datetime import UTC, datetime

import pytest

from ecobici import db
from ecobici.ingest.gbfs_client import StationInformation, StationStatus
from ecobici.ingest.load import load_station_information, load_station_status

DSN = os.environ.get("ECOBICI_TEST_DB_DSN")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not DSN, reason="ECOBICI_TEST_DB_DSN no definido"),
]

TS = datetime(2026, 12, 3, 15, 0, tzinfo=UTC)


@pytest.fixture
def conn():
    with db.connect(DSN) as c:
        db.migrate(c)
        c.execute("TRUNCATE raw.station_status, raw.station_information, raw.ingestion_runs")
        c.commit()
        yield c


def status(station_id: str, bikes: int, ts: datetime = TS) -> StationStatus:
    return StationStatus(station_id=station_id, num_bikes_available=bikes, last_reported=ts)


def test_status_is_idempotent(conn):
    rows = [status("1", 5), status("2", 0)]
    assert load_station_status(conn, TS, rows) == 2
    assert load_station_status(conn, TS, rows) == 0
    count = conn.execute("SELECT count(*) FROM raw.station_status").fetchone()[0]
    assert count == 2
    runs = conn.execute(
        "SELECT rows_received, rows_inserted FROM raw.ingestion_runs ORDER BY run_id"
    ).fetchall()
    assert runs == [(2, 2), (2, 0)]


def test_information_upsert_only_counts_changes(conn):
    info = StationInformation(station_id="1", name="Retiro", lat=-34.59, lon=-58.37, capacity=20)
    assert load_station_information(conn, [info]) == 1
    assert load_station_information(conn, [info]) == 0
    changed = info.model_copy(update={"capacity": 25})
    assert load_station_information(conn, [changed]) == 1
    cap = conn.execute(
        "SELECT capacity FROM raw.station_information WHERE station_id='1'"
    ).fetchone()[0]
    assert cap == 25


# --- Fase 2: recorridos y clima -------------------------------------------------------


def _trips_csv(tmp_path, rows: list[str]):
    header = "id_estacion_origen,fecha_origen_recorrido,id_estacion_destino,duracion_recorrido"
    path = tmp_path / "r.csv"
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def conn2(conn):
    conn.execute("TRUNCATE raw.trips, raw.weather_hourly")
    conn.commit()
    return conn


def test_trips_reload_replaces_only_that_year(conn2, tmp_path):
    from ecobici.ingest.trips import load_trips_file

    y23 = _trips_csv(tmp_path, ["2,2023-05-01 10:00:00,3,600"])
    load_trips_file(conn2, y23, 2023)
    y24 = _trips_csv(tmp_path, ["2,2024-05-01 10:00:00,3,600", "3,2024-05-01 11:00:00,2,300"])
    assert load_trips_file(conn2, y24, 2024).rows_loaded == 2
    assert load_trips_file(conn2, y24, 2024).rows_loaded == 2
    counts = dict(
        conn2.execute(
            "SELECT source_year, count(*) FROM raw.trips GROUP BY 1 ORDER BY 1"
        ).fetchall()
    )
    assert counts == {2023: 1, 2024: 2}
    # 10:00 en Buenos Aires = 13:00 UTC
    hour = conn2.execute(
        "SELECT extract(hour FROM started_at AT TIME ZONE 'UTC') FROM raw.trips "
        "WHERE source_year = 2023"
    ).fetchone()[0]
    assert int(hour) == 13


def test_trips_all_invalid_keeps_previous_data(conn2, tmp_path):
    from ecobici.ingest.trips import load_trips_file

    good = _trips_csv(tmp_path, ["2,2024-05-01 10:00:00,3,600"])
    load_trips_file(conn2, good, 2024)
    bad = _trips_csv(tmp_path, ["x,no-es-fecha,3,600"])
    with pytest.raises(ValueError):
        load_trips_file(conn2, bad, 2024)
    conn2.rollback()
    assert conn2.execute("SELECT count(*) FROM raw.trips").fetchone()[0] == 1


def test_weather_archive_wins_over_forecast(conn2):
    from ecobici.ingest.weather import WeatherHour, load_weather

    ts = datetime(2026, 12, 1, 12, tzinfo=UTC)

    def hour(temp):
        return WeatherHour(ts, temp, temp, 0.0, 50.0, 10.0, 1)

    load_weather(conn2, [hour(20.0)], "forecast", now=ts.replace(hour=0))
    assert load_weather(conn2, [hour(22.0)], "archive") == 1
    # Un pronóstico posterior no pisa el dato del archivo.
    assert load_weather(conn2, [hour(30.0)], "forecast") == 0
    row = conn2.execute(
        "SELECT temperature_c, source, is_forecast FROM raw.weather_hourly"
    ).fetchone()
    assert row == (22.0, "archive", False)


def test_trips_hourly_load_and_reload(conn2, tmp_path):
    from ecobici.ingest.trips import load_trips_hourly

    conn2.execute("TRUNCATE raw.trips_hourly")
    conn2.commit()
    header = (
        "id_estacion_origen,fecha_origen_recorrido,nombre_estacion_origen,lat_estacion_origen,"
        "long_estacion_origen,id_estacion_destino,fecha_destino_recorrido"
    )
    path = tmp_path / "r.csv"
    path.write_text(
        "\n".join(
            [
                header,
                "2,2024-05-01 10:05:00,Retiro,-34.59,-58.37,3,2024-05-01 10:30:00",
                "2,2024-05-01 10:45:00,Retiro,-34.59,-58.37,3,2024-05-01 11:10:00",
                "3,2024-05-01 11:00:00,Plaza,-34.60,-58.40,2,2024-05-01 11:20:00",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    load_trips_hourly(conn2, path, 2024)
    load_trips_hourly(conn2, path, 2024)  # idempotente
    rows = conn2.execute(
        "SELECT station_id, extract(hour FROM hour_start AT TIME ZONE 'UTC')::int, "
        "departures, arrivals FROM raw.trips_hourly ORDER BY 1, 2"
    ).fetchall()
    assert rows == [("2", 13, 2, 0), ("2", 14, 0, 1), ("3", 13, 0, 1), ("3", 14, 1, 1)]
    name = conn2.execute(
        "SELECT name FROM raw.station_information WHERE station_id = '2'"
    ).fetchone()[0]
    assert name == "Retiro"
