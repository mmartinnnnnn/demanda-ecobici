"""DAG de clima: cada hora actualiza el pronóstico y los últimos 7 días desde Open-Meteo.

El histórico largo (para entrenar) se carga una sola vez a mano:
    docker compose exec airflow-scheduler ecobici-ingest weather-archive \
        --start 2023-01-01 --end <ayer>
"""

from __future__ import annotations

from datetime import datetime, timedelta

from airflow.sdk import dag, task


@dag(
    dag_id="ecobici_weather",
    schedule="7 * * * *",
    start_date=datetime(2026, 12, 1),
    catchup=False,
    max_active_runs=1,
    default_args={"owner": "ecobici", "retries": 3, "retry_delay": timedelta(minutes=5)},
    tags=["ecobici", "ingesta", "clima"],
)
def weather():
    @task(execution_timeout=timedelta(minutes=5))
    def ingest_forecast() -> int:
        from ecobici.config import db_dsn_from_env
        from ecobici.ingest.cli import run_weather_forecast

        return run_weather_forecast(db_dsn_from_env())

    ingest_forecast()


weather()
