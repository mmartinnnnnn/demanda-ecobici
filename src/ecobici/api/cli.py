"""`ecobici-api`: levanta la API con uvicorn."""

from __future__ import annotations

import argparse
import os

import uvicorn


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ecobici-api")
    # En Docker escucha en todas las interfaces del contenedor; el puerto se publica afuera.
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    args = parser.parse_args(argv)
    uvicorn.run("ecobici.api.app:app", host=args.host, port=args.port, workers=1)
    return 0
