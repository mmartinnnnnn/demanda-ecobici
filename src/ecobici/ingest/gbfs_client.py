"""Cliente del feed GBFS de Ecobici (API Transporte del GCBA).

La API autentica con client_id y client_secret como query params. Como esos valores
viajan en la URL, este módulo nunca deja que una URL completa llegue a una excepción
o a un log: los errores se re-lanzan como GBFSError con la URL sin query string.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

log = logging.getLogger(__name__)

FEED_STATION_STATUS = "stationStatus"
FEED_STATION_INFORMATION = "stationInformation"

RETRYABLE_STATUS = {429, 500, 502, 503, 504}

M = TypeVar("M", bound="BaseModel")


class GBFSError(RuntimeError):
    pass


def _to_bool(value: Any) -> bool | None:
    """GBFS v1 usa 0/1 y v2 usa true/false; aceptamos ambos."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return None


class StationStatus(BaseModel):
    model_config = ConfigDict(extra="ignore")

    station_id: str
    num_bikes_available: int = Field(ge=0)
    num_bikes_disabled: int | None = Field(default=None, ge=0)
    num_docks_available: int | None = Field(default=None, ge=0)
    num_docks_disabled: int | None = Field(default=None, ge=0)
    last_reported: datetime
    is_installed: bool | None = None
    is_renting: bool | None = None
    is_returning: bool | None = None
    status: str | None = None

    @field_validator("station_id", mode="before")
    @classmethod
    def _id_as_str(cls, v: Any) -> str:
        return str(v)

    @field_validator("last_reported", mode="before")
    @classmethod
    def _epoch_to_dt(cls, v: Any) -> datetime:
        if isinstance(v, int | float):
            return datetime.fromtimestamp(v, tz=UTC)
        return v

    @field_validator("is_installed", "is_renting", "is_returning", mode="before")
    @classmethod
    def _bools(cls, v: Any) -> bool | None:
        return _to_bool(v)


class StationInformation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    station_id: str
    name: str
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    capacity: int | None = Field(default=None, ge=0)
    address: str | None = None
    post_code: str | None = None
    groups: list[str] | None = None

    @field_validator("station_id", "post_code", mode="before")
    @classmethod
    def _as_str(cls, v: Any) -> str | None:
        return None if v is None else str(v)


class FeedSnapshot(BaseModel):
    last_updated: datetime
    stations: list[dict[str, Any]]


class GBFSClient:
    def __init__(
        self,
        base_url: str,
        client_id: str,
        client_secret: str,
        *,
        timeout_s: float = 20.0,
        max_attempts: int = 3,
        backoff_s: float = 2.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._auth = {"client_id": client_id, "client_secret": client_secret}
        self._max_attempts = max_attempts
        self._backoff_s = backoff_s
        self._http = httpx.Client(timeout=timeout_s, transport=transport)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> GBFSClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _get(self, feed: str) -> dict[str, Any]:
        url = f"{self._base_url}/{feed}"
        last_error = "sin intentos"
        for attempt in range(1, self._max_attempts + 1):
            try:
                resp = self._http.get(url, params=self._auth)
            except httpx.HTTPError as e:
                # str(e) puede incluir la URL con credenciales: solo guardamos el tipo.
                last_error = type(e).__name__
            else:
                if resp.status_code == 200:
                    try:
                        return resp.json()
                    except ValueError:
                        raise GBFSError(f"{url}: la respuesta no es JSON válido") from None
                if resp.status_code in (401, 403):
                    raise GBFSError(
                        f"{url}: HTTP {resp.status_code}, revisá BA_CLIENT_ID y BA_CLIENT_SECRET"
                    )
                last_error = f"HTTP {resp.status_code}"
                if resp.status_code not in RETRYABLE_STATUS:
                    break
            if attempt < self._max_attempts:
                log.warning("GBFS %s falló (%s), reintento %d", feed, last_error, attempt)
                time.sleep(self._backoff_s * 2 ** (attempt - 1))
        raise GBFSError(f"{url}: falló después de {self._max_attempts} intentos ({last_error})")

    def _snapshot(self, feed: str) -> FeedSnapshot:
        payload = self._get(feed)
        try:
            data = payload["data"]
            stations = data["stations"]
            last_updated = datetime.fromtimestamp(payload["last_updated"], tz=UTC)
        except (KeyError, TypeError) as e:
            raise GBFSError(f"{feed}: formato GBFS inesperado (falta {e})") from None
        return FeedSnapshot(last_updated=last_updated, stations=stations)

    def station_status(self) -> tuple[datetime, list[StationStatus]]:
        snap = self._snapshot(FEED_STATION_STATUS)
        return snap.last_updated, _parse(snap.stations, StationStatus)

    def station_information(self) -> tuple[datetime, list[StationInformation]]:
        snap = self._snapshot(FEED_STATION_INFORMATION)
        return snap.last_updated, _parse(snap.stations, StationInformation)


def _parse(rows: list[dict[str, Any]], model: type[M]) -> list[M]:
    """Valida fila por fila: una estación con datos rotos no tira abajo toda la corrida."""
    parsed: list[M] = []
    skipped = 0
    for row in rows:
        try:
            parsed.append(model.model_validate(row))
        except ValueError:
            skipped += 1
    if skipped:
        log.warning(
            "%s: %d de %d filas descartadas por validación", model.__name__, skipped, len(rows)
        )
    if rows and not parsed:
        raise GBFSError(f"{model.__name__}: ninguna fila pasó la validación")
    return parsed
