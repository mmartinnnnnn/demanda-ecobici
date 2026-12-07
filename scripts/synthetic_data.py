"""Carga datos sintéticos chicos en la base de ECOBICI_DB_DSN, para probar dbt en CI.

Genera recorridos con patrón diario (picos 8 h y 18 h) para 20 estaciones durante 3 semanas
(o `--days N`) y clima horario, y los carga con los mismos cargadores que usa la ingesta real.
"""

from __future__ import annotations

import argparse
import csv
import os
import random
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ecobici import db
from ecobici.ingest.trips import load_trips_hourly
from ecobici.ingest.weather import WeatherHour, load_weather

START = datetime(2025, 3, 1)
DAYS = 21
STATIONS = 20


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=DAYS)
    days = parser.parse_args().days
    random.seed(42)
    dsn = os.environ["ECOBICI_DB_DSN"]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "recorridos-sinteticos.csv"
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(
                [
                    "id_estacion_origen",
                    "nombre_estacion_origen",
                    "lat_estacion_origen",
                    "long_estacion_origen",
                    "fecha_origen_recorrido",
                    "id_estacion_destino",
                    "fecha_destino_recorrido",
                ]
            )
            for day in range(days):
                for hour in range(24):
                    peak = 6 if hour in (8, 18) else 2 if 7 <= hour <= 21 else 0
                    for station in range(1, STATIONS + 1):
                        for _ in range(random.randint(0, peak)):
                            start = START + timedelta(
                                days=day, hours=hour, minutes=random.randint(0, 59)
                            )
                            end = start + timedelta(minutes=random.randint(5, 50))
                            w.writerow(
                                [
                                    f"{station}BAEcobici",
                                    f"{station:03d} - Estación {station}",
                                    f"-34.6{station % 10}",
                                    f"-58.4{station % 10}",
                                    start.strftime("%Y-%m-%d %H:%M:%S"),
                                    f"{random.randint(1, STATIONS)}BAEcobici",
                                    end.strftime("%Y-%m-%d %H:%M:%S"),
                                ]
                            )
        hours = [
            WeatherHour(
                ts=(START + timedelta(hours=h)).replace(tzinfo=UTC) + timedelta(hours=3),
                temperature_c=20 + random.uniform(-5, 5),
                apparent_temp_c=None,
                precipitation_mm=random.choice([0, 0, 0, 0, 1.5]),
                relative_humidity=60,
                wind_speed_kmh=10,
                weather_code=1,
            )
            for h in range(-24, (days + 1) * 24)
        ]
        with db.connect(dsn) as conn:
            db.migrate(conn)
            load_trips_hourly(conn, path, START.year)
            load_weather(conn, hours, "archive")
    return 0


if __name__ == "__main__":
    sys.exit(main())
