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
import re
import zipfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import psycopg

log = logging.getLogger(__name__)

BA_TZ = ZoneInfo("America/Argentina/Buenos_Aires")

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
