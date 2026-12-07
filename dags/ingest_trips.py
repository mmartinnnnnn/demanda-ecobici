"""DAG de recorridos: el día 3 de cada mes recarga desde BA Data el año en curso y el
anterior, agregados por estación y hora (raw.trips_hourly). Si el archivo del año todavía
no está publicado, no falla.
"""

from __future__ import annotations

import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from airflow.sdk import dag, task


@dag(
    dag_id="ecobici_trips",
    schedule="23 7 3 * *",
    start_date=datetime(2026, 12, 1),
    catchup=False,
    max_active_runs=1,
    default_args={"owner": "ecobici", "retries": 2, "retry_delay": timedelta(minutes=10)},
    tags=["ecobici", "ingesta", "recorridos"],
)
def trips():
    @task(execution_timeout=timedelta(minutes=30))
    def reload_year(offset: int) -> int:
        from ecobici.config import db_dsn_from_env
        from ecobici.ingest.cli import run_trips

        year = datetime.now().year - offset
        with tempfile.TemporaryDirectory(prefix="ecobici-") as tmp:
            return run_trips(db_dsn_from_env(), year, data_dir=Path(tmp), skip_missing=True)

    reload_year(1) >> reload_year(0)


trips()
