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
