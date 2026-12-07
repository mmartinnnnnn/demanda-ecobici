"""Punto de entrada `ecobici-ingest`. Lo usan los DAGs de Airflow y sirve para correrlo a mano.

ecobici-ingest migrate
ecobici-ingest status                      # snapshot de stationStatus (pide BA_CLIENT_*)
ecobici-ingest info                        # stationInformation (pide BA_CLIENT_*)
ecobici-ingest trips --year 2024 --file data/recorridos-realizados-2024.zip
ecobici-ingest trips --year 2024 --url https://.../recorridos-realizados-2024.zip
ecobici-ingest weather-archive --start 2023-01-01 --end 2024-12-31
ecobici-ingest weather-forecast
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from ecobici import db
from ecobici.config import ConfigError, Settings, db_dsn_from_env
from ecobici.ingest.gbfs_client import GBFSClient, GBFSError
from ecobici.ingest.load import load_station_information, load_station_status
from ecobici.ingest.trips import default_trips_url, download, load_trips_file, load_trips_hourly
from ecobici.ingest.weather import OpenMeteoClient, WeatherError, load_weather

log = logging.getLogger("ecobici.ingest")

# El archivo histórico de Open-Meteo pide rangos acotados; partimos en bloques de 1 año.
ARCHIVE_CHUNK_DAYS = 366


def run(command: str, settings: Settings) -> int:
    """Comandos que leen el feed GBFS (requieren credenciales de la API Transporte)."""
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


def run_trips(
    dsn: str,
    year: int,
    file: Path | None = None,
    url: str | None = None,
    data_dir: Path = Path("data/raw"),
    mode: str = "hourly",
    skip_missing: bool = False,
) -> int:
    """Carga un año de recorridos. mode='hourly' guarda solo el agregado por estación y hora
    (entra en una base chica); mode='raw' guarda además cada recorrido en raw.trips."""
    if file is None:
        url = url or default_trips_url(year)
        try:
            file = download(url, data_dir)
        except httpx.HTTPStatusError as e:
            if skip_missing and e.response.status_code == 404:
                log.warning("recorridos %d: todavía no está publicado (%s)", year, url)
                return 0
            raise ValueError(f"no se pudo descargar {url}: HTTP {e.response.status_code}") from None
        except httpx.HTTPError as e:
            raise ValueError(f"no se pudo descargar {url}: {type(e).__name__}") from None
    with db.connect(dsn) as conn:
        db.migrate(conn)
        stats = load_trips_hourly(conn, file, year)
        if mode == "raw":
            stats = load_trips_file(conn, file, year)
        return stats.rows_loaded


def run_weather_archive(dsn: str, start: date, end: date) -> int:
    written = 0
    with db.connect(dsn) as conn, OpenMeteoClient() as client:
        db.migrate(conn)
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(end, chunk_start + timedelta(days=ARCHIVE_CHUNK_DAYS - 1))
            written += load_weather(conn, client.archive(chunk_start, chunk_end), "archive")
            chunk_start = chunk_end + timedelta(days=1)
    return written


def run_weather_forecast(dsn: str) -> int:
    with db.connect(dsn) as conn, OpenMeteoClient() as client:
        db.migrate(conn)
        return load_weather(conn, client.forecast(), "forecast")


def _date(value: str) -> date:
    return date.fromisoformat(value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ecobici-ingest")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    sub.add_parser("status")
    sub.add_parser("info")

    trips = sub.add_parser("trips", help="carga un año de recorridos de BA Data")
    trips.add_argument("--year", type=int, required=True)
    src = trips.add_mutually_exclusive_group()
    src.add_argument("--file", type=Path, help="CSV o ZIP ya descargado")
    src.add_argument("--url", help="URL https del archivo (por defecto, la de BA Data)")
    trips.add_argument("--data-dir", type=Path, default=Path("data/raw"))
    trips.add_argument("--mode", choices=["hourly", "raw"], default="hourly")
    trips.add_argument(
        "--skip-missing",
        action="store_true",
        help="no fallar si el archivo del año todavía no está publicado (404)",
    )

    wa = sub.add_parser("weather-archive", help="clima histórico horario")
    wa.add_argument("--start", type=_date, required=True)
    wa.add_argument("--end", type=_date, required=True)

    sub.add_parser("weather-forecast", help="pronóstico y últimos 7 días")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # httpx loguea cada request con la URL completa (credenciales incluidas) en nivel INFO.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        if args.command in {"migrate", "status", "info"}:
            run(args.command, Settings.from_env())
        elif args.command == "trips":
            run_trips(
                db_dsn_from_env(),
                args.year,
                file=args.file,
                url=args.url,
                data_dir=args.data_dir,
                mode=args.mode,
                skip_missing=args.skip_missing,
            )
        elif args.command == "weather-archive":
            run_weather_archive(db_dsn_from_env(), args.start, args.end)
        elif args.command == "weather-forecast":
            run_weather_forecast(db_dsn_from_env())
    except (ConfigError, GBFSError, WeatherError, ValueError) as e:
        log.error("%s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
