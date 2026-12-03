"""DAGs de ingesta del feed GBFS de Ecobici.

- ecobici_station_status: cada 5 minutos guarda el estado de todas las estaciones.
- ecobici_station_information: una vez por día actualiza la metadata de estaciones.

Las credenciales llegan como variables de entorno del contenedor (ver docker-compose.yml),
no como Airflow Variables, para que no aparezcan en la UI.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from airflow.sdk import dag, task

DEFAULT_ARGS = {
    "owner": "ecobici",
    "retries": 2,
    "retry_delay": timedelta(minutes=1),
}


def _run(command: str) -> int:
    from ecobici.config import Settings
    from ecobici.ingest.cli import run

    return run(command, Settings.from_env())


@dag(
    dag_id="ecobici_station_status",
    schedule="*/5 * * * *",
    start_date=datetime(2026, 12, 1),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(minutes=4),
    default_args=DEFAULT_ARGS,
    tags=["ecobici", "ingesta"],
)
def station_status():
    @task(execution_timeout=timedelta(minutes=3))
    def ingest_status() -> int:
        return _run("status")

    ingest_status()


@dag(
    dag_id="ecobici_station_information",
    schedule="0 4 * * *",
    start_date=datetime(2026, 12, 1),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["ecobici", "ingesta"],
)
def station_information():
    @task(execution_timeout=timedelta(minutes=5))
    def ingest_info() -> int:
        return _run("info")

    ingest_info()


station_status()
station_information()
