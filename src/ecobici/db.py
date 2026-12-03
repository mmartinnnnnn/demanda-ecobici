"""Acceso a Postgres: conexión y migraciones del esquema raw."""

from __future__ import annotations

from importlib import resources

import psycopg


def connect(dsn: str) -> psycopg.Connection:
    return psycopg.connect(dsn, connect_timeout=10, client_encoding="utf8")


def migrate(conn: psycopg.Connection) -> None:
    """Aplica en orden los archivos sql/NNN_*.sql. Todos son idempotentes."""
    sql_dir = resources.files("ecobici") / "sql"
    files = sorted(f for f in sql_dir.iterdir() if f.name.endswith(".sql"))
    with conn.transaction():
        for f in files:
            conn.execute(f.read_text(encoding="utf-8"))
