"""Carga de snapshots GBFS al esquema raw de Postgres.

Cada función abre su propia transacción: o se carga el snapshot entero, o nada.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import psycopg

from ecobici.ingest.gbfs_client import StationInformation, StationStatus

log = logging.getLogger(__name__)

INSERT_STATUS = """
INSERT INTO raw.station_status (
    station_id, last_reported, num_bikes_available, num_bikes_disabled,
    num_docks_available, num_docks_disabled, is_installed, is_renting,
    is_returning, status, feed_last_updated
) VALUES (
    %(station_id)s, %(last_reported)s, %(num_bikes_available)s, %(num_bikes_disabled)s,
    %(num_docks_available)s, %(num_docks_disabled)s, %(is_installed)s, %(is_renting)s,
    %(is_returning)s, %(status)s, %(feed_last_updated)s
)
ON CONFLICT (station_id, last_reported) DO NOTHING
"""

UPSERT_INFO = """
INSERT INTO raw.station_information (
    station_id, name, lat, lon, capacity, address, post_code, groups
) VALUES (
    %(station_id)s, %(name)s, %(lat)s, %(lon)s, %(capacity)s, %(address)s,
    %(post_code)s, %(groups)s
)
ON CONFLICT (station_id) DO UPDATE SET
    name = EXCLUDED.name,
    lat = EXCLUDED.lat,
    lon = EXCLUDED.lon,
    capacity = EXCLUDED.capacity,
    address = EXCLUDED.address,
    post_code = EXCLUDED.post_code,
    groups = EXCLUDED.groups,
    updated_at = now()
WHERE (raw.station_information.name, raw.station_information.lat,
       raw.station_information.lon, raw.station_information.capacity,
       raw.station_information.address, raw.station_information.post_code,
       raw.station_information.groups)
  IS DISTINCT FROM
      (EXCLUDED.name, EXCLUDED.lat, EXCLUDED.lon, EXCLUDED.capacity,
       EXCLUDED.address, EXCLUDED.post_code, EXCLUDED.groups)
"""

INSERT_RUN = """
INSERT INTO raw.ingestion_runs (feed, started_at, finished_at, rows_received, rows_inserted)
VALUES (%s, %s, now(), %s, %s)
"""


def _executemany_count(cur: psycopg.Cursor, sql: str, rows: list[dict]) -> int:
    """Ejecuta un INSERT por fila y suma cuántas se escribieron de verdad."""
    inserted = 0
    for row in rows:
        cur.execute(sql, row)
        inserted += cur.rowcount
    return inserted


def load_station_status(
    conn: psycopg.Connection,
    feed_last_updated: datetime,
    stations: list[StationStatus],
    started_at: datetime | None = None,
) -> int:
    started_at = started_at or datetime.now(UTC)
    rows = [{**s.model_dump(), "feed_last_updated": feed_last_updated} for s in stations]
    with conn.transaction(), conn.cursor() as cur:
        inserted = _executemany_count(cur, INSERT_STATUS, rows)
        cur.execute(INSERT_RUN, ("stationStatus", started_at, len(rows), inserted))
    log.info("stationStatus: %d recibidas, %d nuevas", len(rows), inserted)
    return inserted


def load_station_information(
    conn: psycopg.Connection,
    stations: list[StationInformation],
    started_at: datetime | None = None,
) -> int:
    started_at = started_at or datetime.now(UTC)
    rows = [s.model_dump() for s in stations]
    with conn.transaction(), conn.cursor() as cur:
        changed = _executemany_count(cur, UPSERT_INFO, rows)
        cur.execute(INSERT_RUN, ("stationInformation", started_at, len(rows), changed))
    log.info("stationInformation: %d recibidas, %d nuevas o modificadas", len(rows), changed)
    return changed
