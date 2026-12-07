"""Clima horario de Buenos Aires desde Open-Meteo (sin API key).

- archive(): datos históricos (reanálisis ERA5), con unos días de demora. Para entrenar.
- forecast(): pronóstico de los próximos días más algunos días pasados. Para servir y
  para cubrir el hueco hasta que el archivo histórico se actualiza.

Todo se pide y se guarda en UTC.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import httpx
import psycopg

log = logging.getLogger(__name__)

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

# Obelisco: centro de la red de estaciones.
BA_LAT = -34.6037
BA_LON = -58.3816

HOURLY_VARS = {
    "temperature_2m": "temperature_c",
    "apparent_temperature": "apparent_temp_c",
    "precipitation": "precipitation_mm",
    "relative_humidity_2m": "relative_humidity",
    "wind_speed_10m": "wind_speed_kmh",
    "weather_code": "weather_code",
}


class WeatherError(RuntimeError):
    pass


@dataclass(frozen=True)
class WeatherHour:
    ts: datetime
    temperature_c: float | None
    apparent_temp_c: float | None
    precipitation_mm: float | None
    relative_humidity: float | None
    wind_speed_kmh: float | None
    weather_code: int | None


def parse_hourly(payload: dict[str, Any]) -> list[WeatherHour]:
    try:
        hourly = payload["hourly"]
        times = hourly["time"]
    except (KeyError, TypeError):
        raise WeatherError("respuesta de Open-Meteo sin bloque 'hourly'") from None
    n = len(times)
    columns = {}
    for api_name, field in HOURLY_VARS.items():
        values = hourly.get(api_name) or [None] * n
        if len(values) != n:
            raise WeatherError(f"'{api_name}' tiene {len(values)} valores y 'time' tiene {n}")
        columns[field] = values
    hours = []
    for i, t in enumerate(times):
        ts = datetime.fromisoformat(t).replace(tzinfo=UTC)
        code = columns["weather_code"][i]
        hours.append(
            WeatherHour(
                ts=ts,
                temperature_c=columns["temperature_c"][i],
                apparent_temp_c=columns["apparent_temp_c"][i],
                precipitation_mm=columns["precipitation_mm"][i],
                relative_humidity=columns["relative_humidity"][i],
                wind_speed_kmh=columns["wind_speed_kmh"][i],
                weather_code=None if code is None else int(code),
            )
        )
    # El archivo devuelve null para las horas que todavía no procesó: no sirven.
    return [h for h in hours if h.temperature_c is not None]


class OpenMeteoClient:
    def __init__(
        self,
        *,
        lat: float = BA_LAT,
        lon: float = BA_LON,
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base = {
            "latitude": lat,
            "longitude": lon,
            "hourly": ",".join(HOURLY_VARS),
            "timezone": "UTC",
            "wind_speed_unit": "kmh",
        }
        self._http = httpx.Client(timeout=timeout_s, transport=transport)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> OpenMeteoClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _get(self, url: str, params: dict[str, Any]) -> list[WeatherHour]:
        try:
            resp = self._http.get(url, params={**self._base, **params})
        except httpx.HTTPError as e:
            raise WeatherError(f"{url}: {type(e).__name__}") from None
        if resp.status_code != 200:
            reason = ""
            try:
                reason = resp.json().get("reason", "")
            except ValueError:
                pass
            raise WeatherError(f"{url}: HTTP {resp.status_code} {reason}".strip())
        return parse_hourly(resp.json())

    def archive(self, start: date, end: date) -> list[WeatherHour]:
        if end < start:
            raise ValueError("end tiene que ser posterior a start")
        return self._get(
            ARCHIVE_URL, {"start_date": start.isoformat(), "end_date": end.isoformat()}
        )

    def forecast(self, *, past_days: int = 7, forecast_days: int = 3) -> list[WeatherHour]:
        return self._get(FORECAST_URL, {"past_days": past_days, "forecast_days": forecast_days})


# Carga en bloque: COPY a una tabla temporal y un solo INSERT ... ON CONFLICT.
# Escribir fila por fila hace un viaje de red por hora de clima; con la base lejos
# (GitHub Actions en EE.UU., Neon en São Paulo) eso son minutos para un año de datos.
CREATE_STAGE = """
CREATE TEMP TABLE weather_stage (
    ts                 TIMESTAMPTZ,
    temperature_c      DOUBLE PRECISION,
    apparent_temp_c    DOUBLE PRECISION,
    precipitation_mm   DOUBLE PRECISION,
    relative_humidity  DOUBLE PRECISION,
    wind_speed_kmh     DOUBLE PRECISION,
    weather_code       INTEGER,
    is_forecast        BOOLEAN,
    source             TEXT
) ON COMMIT DROP
"""

COPY_STAGE = """
COPY weather_stage (
    ts, temperature_c, apparent_temp_c, precipitation_mm, relative_humidity,
    wind_speed_kmh, weather_code, is_forecast, source
) FROM STDIN
"""

MERGE_STAGE = """
INSERT INTO raw.weather_hourly (
    ts, temperature_c, apparent_temp_c, precipitation_mm, relative_humidity,
    wind_speed_kmh, weather_code, is_forecast, source, fetched_at
)
SELECT DISTINCT ON (ts)
    ts, temperature_c, apparent_temp_c, precipitation_mm, relative_humidity,
    wind_speed_kmh, weather_code, is_forecast, source, now()
FROM weather_stage
ORDER BY ts
ON CONFLICT (ts) DO UPDATE SET
    temperature_c = EXCLUDED.temperature_c,
    apparent_temp_c = EXCLUDED.apparent_temp_c,
    precipitation_mm = EXCLUDED.precipitation_mm,
    relative_humidity = EXCLUDED.relative_humidity,
    wind_speed_kmh = EXCLUDED.wind_speed_kmh,
    weather_code = EXCLUDED.weather_code,
    is_forecast = EXCLUDED.is_forecast,
    source = EXCLUDED.source,
    fetched_at = now()
-- Un dato del archivo histórico nunca se pisa con uno del pronóstico.
WHERE raw.weather_hourly.source <> 'archive' OR EXCLUDED.source = 'archive'
"""


def load_weather(
    conn: psycopg.Connection,
    hours: list[WeatherHour],
    source: str,
    now: datetime | None = None,
) -> int:
    if source not in {"archive", "forecast"}:
        raise ValueError(f"source inválido: {source}")
    now = now or datetime.now(UTC)
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(CREATE_STAGE)
        with cur.copy(COPY_STAGE) as copy:
            for h in hours:
                copy.write_row(
                    (
                        h.ts,
                        h.temperature_c,
                        h.apparent_temp_c,
                        h.precipitation_mm,
                        h.relative_humidity,
                        h.wind_speed_kmh,
                        h.weather_code,
                        source == "forecast" and h.ts > now,
                        source,
                    )
                )
        cur.execute(MERGE_STAGE)
        written = cur.rowcount
    log.info("clima (%s): %d horas recibidas, %d escritas", source, len(hours), written)
    return written
