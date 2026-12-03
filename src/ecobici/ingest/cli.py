"""Punto de entrada: `ecobici-ingest {migrate,status,info}`.

Lo usan los DAGs de Airflow y también sirve para correrlo a mano.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import UTC, datetime

from ecobici import db
from ecobici.config import ConfigError, Settings
from ecobici.ingest.gbfs_client import GBFSClient, GBFSError
from ecobici.ingest.load import load_station_information, load_station_status

log = logging.getLogger("ecobici.ingest")


def run(command: str, settings: Settings) -> int:
    started_at = datetime.now(UTC)
    with db.connect(settings.db_dsn) as conn:
        db.migrate(conn)
        if command == "migrate":
            return 0
        with GBFSClient(
            settings.gbfs_base_url,
            settings.client_id,
            settings.client_secret,
            timeout_s=settings.http_timeout_s,
        ) as client:
            if command == "status":
                feed_ts, stations = client.station_status()
                return load_station_status(conn, feed_ts, stations, started_at)
            if command == "info":
                _, stations = client.station_information()
                return load_station_information(conn, stations, started_at)
    raise ValueError(f"comando desconocido: {command}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ecobici-ingest")
    parser.add_argument("command", choices=["migrate", "status", "info"])
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # httpx loguea cada request con la URL completa (credenciales incluidas) en nivel INFO.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        run(args.command, Settings.from_env())
    except (ConfigError, GBFSError) as e:
        log.error("%s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
