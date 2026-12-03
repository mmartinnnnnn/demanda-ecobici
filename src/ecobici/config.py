"""Configuración leída de variables de entorno.

Las credenciales nunca se escriben en el código ni en logs: se leen de BA_CLIENT_ID y
BA_CLIENT_SECRET (ver .env.example).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

DEFAULT_GBFS_BASE_URL = "https://apitransporte.buenosaires.gob.ar/ecobici/gbfs"


class ConfigError(RuntimeError):
    pass


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"Falta la variable de entorno {name}")
    return value


def db_dsn_from_env() -> str:
    return _require("ECOBICI_DB_DSN")


@dataclass(frozen=True)
class Settings:
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    db_dsn: str = field(repr=False)
    gbfs_base_url: str = DEFAULT_GBFS_BASE_URL
    http_timeout_s: float = 20.0

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            client_id=_require("BA_CLIENT_ID"),
            client_secret=_require("BA_CLIENT_SECRET"),
            db_dsn=db_dsn_from_env(),
            gbfs_base_url=os.environ.get("GBFS_BASE_URL", DEFAULT_GBFS_BASE_URL).rstrip("/"),
            http_timeout_s=float(os.environ.get("HTTP_TIMEOUT_S", "20")),
        )
