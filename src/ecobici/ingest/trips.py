"""Carga de recorridos históricos de Ecobici publicados en BA Data.

Los archivos anuales (`recorridos-realizados-AAAA`, CSV o ZIP con un CSV adentro)
no tienen un esquema estable: cambian mayúsculas, nombres de columnas, el formato de
los ids de estación (`2` en unos años, `2BAEcobici` en otros) y el de la duración.
Este módulo normaliza todo a raw.trips y descarta filas que no se pueden usar.

Recarga por año: borra el año y vuelve a insertarlo en una sola transacción, así que
correrlo dos veces con el mismo archivo deja el mismo resultado.
"""

from __future__ import annotations

import csv
import io
import logging
import os
import re
import zipfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import psycopg

log = logging.getLogger(__name__)

BA_TZ = ZoneInfo("America/Argentina/Buenos_Aires")

# Archivos anuales de BA Data (dataset "bicicletas-publicas"). Si cambia la ruta, se puede
# pasar otra con --url o con la variable de entorno TRIPS_URL_TEMPLATE.
TRIPS_URL_TEMPLATE = os.environ.get(
    "TRIPS_URL_TEMPLATE",
    "https://cdn.buenosaires.gob.ar/datosabiertos/datasets/transporte-y-obras-publicas/"
    "bicicletas-publicas/recorridos-realizados-{year}.zip",
)

# Nombre normalizado -> posibles nombres de columna en los archivos (en minúsculas).
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "trip_id": ("id_recorrido", "id"),
    "started_at": ("fecha_origen_recorrido", "fecha_origen", "origen_fecha"),
    "ended_at": ("fecha_destino_recorrido", "fecha_destino", "destino_fecha"),
    "duration": ("duracion_recorrido", "duracion"),
    "origin_station_id": ("id_estacion_origen", "id_estacion_inicio", "estacion_origen_id"),
    "dest_station_id": ("id_estacion_destino", "id_estacion_fin", "estacion_destino_id"),
    "user_id": ("id_usuario", "usuario_id"),
    "bike_model": ("modelo_bicicleta", "modelo"),
    "gender": ("genero", "género", "gender"),
    # Metadata de estaciones: sin la API GBFS, es la única fuente de nombre y ubicación.
    "origin_name": ("nombre_estacion_origen",),
    "origin_address": ("direccion_estacion_origen",),
    "origin_lat": ("lat_estacion_origen",),
    "origin_lon": ("long_estacion_origen", "lon_estacion_origen"),
    "dest_name": ("nombre_estacion_destino",),
    "dest_address": ("direccion_estacion_destino",),
    "dest_lat": ("lat_estacion_destino",),
    "dest_lon": ("long_estacion_destino", "lon_estacion_destino"),
}
REQUIRED = ("started_at", "origin_station_id")

DATE_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%Y-%m-%d %H:%M",
)

# Recorridos de más de 1 día son errores de registro (bici no devuelta, anclaje fallido).
MAX_DURATION_S = 24 * 3600

_DIGITS = re.compile(r"\d+")


@dataclass(frozen=True)
class Trip:
    trip_id: str | None
    started_at: datetime
    ended_at: datetime | None
    duration_s: int | None
    origin_station_id: str
    dest_station_id: str | None
    user_id: str | None
    bike_model: str | None
    gender: str | None
    origin: StationMeta | None = None
    dest: StationMeta | None = None


@dataclass(frozen=True)
class StationMeta:
    name: str | None
    address: str | None
    lat: float | None
    lon: float | None


@dataclass
class LoadStats:
    rows_read: int = 0
    rows_loaded: int = 0
    rows_skipped: int = 0


def normalize_station_id(value: str | None) -> str | None:
    """'2BAEcobici' -> '2', '002' -> '2', '2.0' -> '2'. Coincide con station_id del GBFS."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if re.fullmatch(r"\d+\.0+", value):
        value = value.split(".")[0]
    m = _DIGITS.match(value)
    if not m:
        return None
    return str(int(m.group()))


def parse_datetime(value: str | None) -> datetime | None:
    """Fechas de BA Data en hora local de Buenos Aires -> datetime con zona."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=BA_TZ)
        except ValueError:
            continue
    return None


def parse_duration_s(value: str | None) -> int | None:
    """Acepta '1142', '1,142', '1142.0' (segundos) y '00:19:02' (H:M:S)."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if ":" in value:
        parts = value.split(":")
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            h, m, s = (int(p) for p in parts)
            return h * 3600 + m * 60 + s
        return None
    cleaned = value.replace(",", "")
    try:
        return int(float(cleaned))
    except ValueError:
        return None


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


def _coord(value: str | None, lo: float, hi: float) -> float | None:
    value = _clean(value)
    if value is None:
        return None
    try:
        x = float(value.replace(",", "."))
    except ValueError:
        return None
    return x if lo <= x <= hi else None


def _station_meta(row, get, prefix: str) -> StationMeta | None:
    meta = StationMeta(
        name=_clean(get(row, f"{prefix}_name")),
        address=_clean(get(row, f"{prefix}_address")),
        # Caja amplia alrededor de CABA: descarta coordenadas en 0 o con signo invertido.
        lat=_coord(get(row, f"{prefix}_lat"), -35.0, -34.3),
        lon=_coord(get(row, f"{prefix}_lon"), -58.8, -58.2),
    )
    if meta == StationMeta(None, None, None, None):
        return None
    return meta


def resolve_columns(header: Iterable[str]) -> dict[str, str]:
    """Mapea nombres normalizados a los nombres reales del archivo."""
    by_lower = {h.strip().lower().lstrip("﻿"): h for h in header}
    resolved: dict[str, str] = {}
    for target, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if alias in by_lower:
                resolved[target] = by_lower[alias]
                break
    missing = [c for c in REQUIRED if c not in resolved]
    if missing:
        raise ValueError(f"faltan columnas obligatorias {missing}; encabezado: {list(by_lower)}")
    return resolved


def parse_rows(reader: csv.DictReader, stats: LoadStats) -> Iterator[Trip]:
    cols = resolve_columns(reader.fieldnames or [])

    def get(row: dict[str, str], key: str) -> str | None:
        col = cols.get(key)
        return row.get(col) if col else None

    for row in reader:
        stats.rows_read += 1
        started = parse_datetime(get(row, "started_at"))
        origin = normalize_station_id(get(row, "origin_station_id"))
        if started is None or origin is None:
            stats.rows_skipped += 1
            continue
        ended = parse_datetime(get(row, "ended_at"))
        duration = parse_duration_s(get(row, "duration"))
        if duration is None and ended is not None:
            duration = int((ended - started).total_seconds())
        if duration is not None and not (0 <= duration <= MAX_DURATION_S):
            stats.rows_skipped += 1
            continue
        yield Trip(
            trip_id=_clean(get(row, "trip_id")),
            started_at=started,
            ended_at=ended,
            duration_s=duration,
            origin_station_id=origin,
            dest_station_id=normalize_station_id(get(row, "dest_station_id")),
            user_id=_clean(get(row, "user_id")),
            bike_model=_clean(get(row, "bike_model")),
            gender=_clean(get(row, "gender")),
            origin=_station_meta(row, get, "origin"),
            dest=_station_meta(row, get, "dest"),
        )


def _sniff_delimiter(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;").delimiter
    except csv.Error:
        return ","


@contextmanager
def open_trips_csv(path: Path) -> Iterator[csv.DictReader]:
    """Abre un CSV o el primer CSV dentro de un ZIP, como texto UTF-8."""
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if not names:
                raise ValueError(f"{path.name}: el ZIP no tiene ningún CSV")
            if len(names) > 1:
                log.warning("%s: hay %d CSV, uso %s", path.name, len(names), names[0])
            with zf.open(names[0]) as raw:
                text = io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace", newline="")
                yield _reader(text)
    else:
        with path.open(encoding="utf-8-sig", errors="replace", newline="") as text:
            yield _reader(text)


def _reader(text: io.TextIOBase) -> csv.DictReader:
    sample = text.read(8192)
    text.seek(0)
    return csv.DictReader(text, delimiter=_sniff_delimiter(sample))


COPY_SQL = """
COPY raw.trips (
    trip_id, started_at, ended_at, duration_s, origin_station_id, dest_station_id,
    user_id, bike_model, gender, source_year
) FROM STDIN
"""


def load_trips_file(conn: psycopg.Connection, path: Path, year: int) -> LoadStats:
    """Reemplaza en raw.trips todos los recorridos del año `year` con el contenido del archivo."""
    stats = LoadStats()
    with open_trips_csv(path) as reader, conn.transaction(), conn.cursor() as cur:
        cur.execute("DELETE FROM raw.trips WHERE source_year = %s", (year,))
        with cur.copy(COPY_SQL) as copy:
            for t in parse_rows(reader, stats):
                copy.write_row(
                    (
                        t.trip_id,
                        t.started_at,
                        t.ended_at,
                        t.duration_s,
                        t.origin_station_id,
                        t.dest_station_id,
                        t.user_id,
                        t.bike_model,
                        t.gender,
                        year,
                    )
                )
                stats.rows_loaded += 1
        if stats.rows_read and stats.rows_loaded == 0:
            raise ValueError(f"{path.name}: ninguna fila válida, no se reemplaza el año {year}")
    log.info(
        "recorridos %d: %d leídas, %d cargadas, %d descartadas",
        year,
        stats.rows_read,
        stats.rows_loaded,
        stats.rows_skipped,
    )
    return stats


def download(url: str, dest_dir: Path, *, timeout_s: float = 60.0) -> Path:
    """Descarga un archivo de BA Data en streaming. Devuelve la ruta local."""
    if not url.startswith("https://"):
        raise ValueError("solo se aceptan URLs https")
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = url.rsplit("/", 1)[-1].split("?")[0] or "recorridos.zip"
    dest = dest_dir / name
    tmp = dest.with_suffix(dest.suffix + ".part")
    with httpx.stream("GET", url, timeout=timeout_s, follow_redirects=True) as resp:
        resp.raise_for_status()
        with tmp.open("wb") as f:
            for chunk in resp.iter_bytes(1 << 20):
                f.write(chunk)
    tmp.replace(dest)
    log.info("descargado %s (%.1f MB)", dest.name, dest.stat().st_size / 1e6)
    return dest


# --- Agregado por estación y hora --------------------------------------------------------


@dataclass
class HourlyAggregate:
    """Salidas y llegadas por (estación, hora UTC) y la metadata vista de cada estación."""

    counts: dict[tuple[str, datetime], list[int]] = field(default_factory=dict)
    stations: dict[str, StationMeta] = field(default_factory=dict)

    def add(self, trip: Trip) -> None:
        dep_key = (trip.origin_station_id, _floor_hour(trip.started_at))
        self.counts.setdefault(dep_key, [0, 0])[0] += 1
        if trip.dest_station_id and trip.ended_at:
            arr_key = (trip.dest_station_id, _floor_hour(trip.ended_at))
            self.counts.setdefault(arr_key, [0, 0])[1] += 1
        if trip.origin:
            self._remember(trip.origin_station_id, trip.origin)
        if trip.dest_station_id and trip.dest:
            self._remember(trip.dest_station_id, trip.dest)

    def _remember(self, station_id: str, meta: StationMeta) -> None:
        # Nos quedamos con la primera metadata completa (nombre y coordenadas).
        current = self.stations.get(station_id)
        if current is None or (current.lat is None and meta.lat is not None):
            self.stations[station_id] = meta


def _floor_hour(dt: datetime) -> datetime:
    return dt.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def aggregate_hourly(trips: Iterable[Trip]) -> HourlyAggregate:
    agg = HourlyAggregate()
    for t in trips:
        agg.add(t)
    return agg


COPY_HOURLY_SQL = """
COPY raw.trips_hourly (source_year, station_id, hour_start, departures, arrivals) FROM STDIN
"""

# Las estaciones que aparecen en los recorridos completan raw.station_information.
# Si la fila ya existe (por ejemplo, cargada desde el GBFS), solo se completan los vacíos.
UPSERT_STATION_FROM_TRIPS = """
INSERT INTO raw.station_information (station_id, name, lat, lon, address)
VALUES (%(station_id)s, %(name)s, %(lat)s, %(lon)s, %(address)s)
ON CONFLICT (station_id) DO UPDATE SET
    name = coalesce(raw.station_information.name, EXCLUDED.name),
    lat = coalesce(raw.station_information.lat, EXCLUDED.lat),
    lon = coalesce(raw.station_information.lon, EXCLUDED.lon),
    address = coalesce(raw.station_information.address, EXCLUDED.address)
"""


def load_trips_hourly(conn: psycopg.Connection, path: Path, year: int) -> LoadStats:
    """Reemplaza en raw.trips_hourly el año `year` con el agregado del archivo.

    No guarda los recorridos individuales: es el modo pensado para bases chicas (Neon gratis).
    """
    stats = LoadStats()
    with open_trips_csv(path) as reader:
        agg = aggregate_hourly(parse_rows(reader, stats))
    stats.rows_loaded = stats.rows_read - stats.rows_skipped
    if stats.rows_read and not agg.counts:
        raise ValueError(f"{path.name}: ninguna fila válida, no se reemplaza el año {year}")
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("DELETE FROM raw.trips_hourly WHERE source_year = %s", (year,))
        with cur.copy(COPY_HOURLY_SQL) as copy:
            for (station_id, hour), (dep, arr) in agg.counts.items():
                copy.write_row((year, station_id, hour, dep, arr))
        station_rows = [
            {
                "station_id": station_id,
                "name": meta.name,
                "lat": meta.lat,
                "lon": meta.lon,
                "address": meta.address,
            }
            for station_id, meta in agg.stations.items()
            if meta.name is not None and meta.lat is not None and meta.lon is not None
        ]
        # executemany manda todas las filas en un solo pipeline (no una ida y vuelta por fila).
        cur.executemany(UPSERT_STATION_FROM_TRIPS, station_rows)
    log.info(
        "recorridos %d (agregado): %d leídas, %d válidas, %d filas estación-hora, %d estaciones",
        year,
        stats.rows_read,
        stats.rows_loaded,
        len(agg.counts),
        len(agg.stations),
    )
    return stats


def default_trips_url(year: int) -> str:
    return TRIPS_URL_TEMPLATE.format(year=year)
