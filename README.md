# demanda-ecobici

¿Cuántas bicis va a haber disponibles en cada estación de Ecobici (Buenos Aires) dentro de 1 a 3 horas?

Proyecto de ML e ingeniería de datos de punta a punta: ingesta continua del feed GBFS oficial (programada con GitHub Actions, o con Airflow en Docker), features con dbt, modelos de series de tiempo (baseline y XGBoost con validación temporal y clima como variable exógena), registro en MLflow, API con FastAPI en Docker y dashboard en Streamlit.

## Estado

| Fase | Contenido | Estado |
|---|---|---|
| 1. Ingesta | Cliente GBFS, Postgres, GitHub Actions cada 15 min (o Airflow) | ✅ |
| 2. Históricos y clima | Recorridos de BA Data, Open-Meteo, EDA | ✅ |
| 3. Features | Modelos dbt: staging, intermediate, marts | ⏳ |
| 4. Modelado | Baselines, XGBoost, validación temporal, MLflow | ⏳ |
| 5. Serving | FastAPI en Docker | ⏳ |
| 6. Dashboard | Streamlit | ⏳ |

## Arquitectura

```
API Transporte GCBA (GBFS) ──┐  stationStatus cada 15 min · stationInformation diario
Open-Meteo ──────────────────┤  clima cada hora
                             ▼
        GitHub Actions (cron) ──► ecobici-ingest ──► Postgres en Neon (plan gratis)
                                                     raw.station_status
                                                     raw.station_information
                                                     raw.weather_hourly
                                                     raw.ingestion_runs
BA Data (recorridos, carga anual a mano) ──────────► raw.trips
```

La ingesta corre gratis en GitHub Actions y escribe en un Postgres gratuito de Neon: no hace falta ninguna máquina prendida ([docs/ingesta-gratis.md](docs/ingesta-gratis.md)). La misma CLI corre también con Airflow en Docker (`docker-compose.yml`) para quien tenga un servidor ([docs/oracle-vm.md](docs/oracle-vm.md)).

- **Idempotente:** `raw.station_status` tiene clave `(station_id, last_reported)`, así que reingestar el mismo snapshot no duplica filas.
- **Tolerante a fallos:** reintentos con backoff ante 5xx o errores de red; una estación con datos inválidos se descarta sin cortar la corrida.
- **Sin filtrar credenciales:** la API pide `client_id` y `client_secret` en la URL. El cliente nunca deja que esa URL llegue a una excepción o a un log.
- **Observabilidad:** cada corrida queda en `raw.ingestion_runs` (filas recibidas y nuevas), lo que permite detectar huecos.

## Cargar históricos y clima (fase 2)

No necesitan credenciales de la API Transporte. Se corren desde tu máquina contra el Postgres del compose:

```bash
pip install -e .
export ECOBICI_DB_DSN=postgresql://ecobici:<ECOBICI_DB_PASSWORD>@localhost:5432/ecobici
```

```bash
# 1. Recorridos: bajá el archivo del año desde https://data.buenosaires.gob.ar/dataset/bicicletas-publicas
#    (o copiá su URL) y cargalo. Recargar un año reemplaza solo ese año.
ecobici-ingest trips --year 2024 --file data/raw/recorridos-realizados-2024.zip
ecobici-ingest trips --year 2024 --url https://<url-del-archivo-en-BA-Data>

# 2. Clima histórico horario (Open-Meteo, sin API key)
ecobici-ingest weather-archive --start 2023-01-01 --end 2024-12-31

# 3. EDA
pip install -e ".[analysis]"
jupyter lab notebooks/01_eda.ipynb
```

El pronóstico del clima se actualiza solo cada hora con el DAG `ecobici_weather`.

Los archivos de recorridos cambian de formato entre años (nombres de columnas, ids de estación como `2` o `2BAEcobici`, separador `,` o `;`, duración en segundos o `H:M:S`). El cargador normaliza todo y descarta filas sin fecha o estación de origen y recorridos de más de 24 h.

## Correr en local

Requisitos: Docker y credenciales de la [API Transporte](https://api-transporte.buenosaires.gob.ar/registro).

```bash
cp .env.example .env
./scripts/generate_secrets.sh     # pegá la salida en .env y completá BA_CLIENT_ID / BA_CLIENT_SECRET
docker compose up -d --build
```

Airflow queda en http://localhost:8080. Para la ingesta 24/7 sin servidor, ver [docs/ingesta-gratis.md](docs/ingesta-gratis.md).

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
- **Clima:** [Open-Meteo](https://open-meteo.com/), histórico (ERA5) y pronóstico horario, sin API key.
