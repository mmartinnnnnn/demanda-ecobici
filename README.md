# demanda-ecobici

¿Cuántas bicis va a haber disponibles en cada estación de Ecobici (Buenos Aires) dentro de 1 a 3 horas?

Proyecto de ML e ingeniería de datos de punta a punta: ingesta continua del feed GBFS oficial, orquestación con Airflow, features con dbt, modelos de series de tiempo (baseline y XGBoost con validación temporal y clima como variable exógena), registro en MLflow, API con FastAPI en Docker y dashboard en Streamlit.

## Estado

| Fase | Contenido | Estado |
|---|---|---|
| 1. Ingesta | Cliente GBFS, Postgres, DAGs de Airflow cada 5 min | ✅ |
| 2. Históricos y clima | Recorridos de BA Data, Open-Meteo, EDA | ⏳ |
| 3. Features | Modelos dbt: staging, intermediate, marts | ⏳ |
| 4. Modelado | Baselines, XGBoost, validación temporal, MLflow | ⏳ |
| 5. Serving | FastAPI en Docker | ⏳ |
| 6. Dashboard | Streamlit | ⏳ |

## Arquitectura (fase 1)

```
API Transporte GCBA (GBFS)
   │  stationStatus cada 5 min · stationInformation diario
   ▼
Airflow (LocalExecutor) ──► ecobici-ingest ──► Postgres (raw.station_status,
                                                        raw.station_information,
                                                        raw.ingestion_runs)
```

- **Idempotente:** `raw.station_status` tiene clave `(station_id, last_reported)`, así que reingestar el mismo snapshot no duplica filas.
- **Tolerante a fallos:** reintentos con backoff ante 5xx o errores de red; una estación con datos inválidos se descarta sin cortar la corrida.
- **Sin filtrar credenciales:** la API pide `client_id` y `client_secret` en la URL. El cliente nunca deja que esa URL llegue a una excepción o a un log.
- **Observabilidad:** cada corrida queda en `raw.ingestion_runs` (filas recibidas y nuevas), lo que permite detectar huecos.

## Correr en local

Requisitos: Docker y credenciales de la [API Transporte](https://api-transporte.buenosaires.gob.ar/registro).

```bash
cp .env.example .env
./scripts/generate_secrets.sh     # pegá la salida en .env y completá BA_CLIENT_ID / BA_CLIENT_SECRET
docker compose up -d --build
```

Airflow queda en http://localhost:8080. Para el despliegue 24/7 en una VM gratis, ver [docs/oracle-vm.md](docs/oracle-vm.md).

## Desarrollo

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest                    # tests unitarios
ruff check . && ruff format --check .

# Tests de carga contra Postgres real
docker compose up -d postgres
ECOBICI_TEST_DB_DSN=postgresql://ecobici:<pass>@localhost:5432/ecobici pytest -m integration
```

## Datos

- **Estado de estaciones:** feed GBFS de Ecobici en la API Transporte del GCBA (requiere registro gratuito).
- **Recorridos históricos:** dataset `bicicletas-publicas` de [BA Data](https://data.buenosaires.gob.ar/).
- **Clima:** [Open-Meteo](https://open-meteo.com/) (fases siguientes).
