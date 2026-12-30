# demanda-ecobici

**[Ver el dashboard en vivo](https://demanda-ecobici-95euftxkwwdw8gmnngoxmk.streamlit.app/)** (si está dormido, tocá "Yes, get this app back up!").

[![Dashboard: pronóstico de salidas por hora en toda la red](docs/img/dashboard.png)](https://demanda-ecobici-95euftxkwwdw8gmnngoxmk.streamlit.app/)

**Resultado principal:** XGBoost reduce el MAE entre 3,8% y 8,8% frente al promedio histórico (el baseline más difícil) en el pronóstico a 1, 2 y 3 horas. 416 estaciones, 9,8 M de filas, backtest con validación temporal, tests y CI. [Ver tabla completa](#resultados).

**Stack:** Python · PostgreSQL (Neon) · dbt · DuckDB · XGBoost · MLflow · FastAPI · Docker · Streamlit · GitHub Actions

¿Cuántas bicis van a salir y llegar a cada estación de Ecobici (Buenos Aires) en las próximas 1 a 3 horas? ¿Y en cada hora de los próximos 7 días?

Proyecto de ML e ingeniería de datos de punta a punta, armado solo con datos públicos y servicios gratuitos: ingesta programada (GitHub Actions, o Airflow en Docker), features con dbt, modelos de series de tiempo (baseline y XGBoost con validación temporal y clima como variable exógena), registro en MLflow, API con FastAPI en Docker y dashboard en Streamlit (publicado gratis en Streamlit Community Cloud).

**Presentación:** [recorrido por la arquitectura, el sistema y las tecnologías, fase por fase](docs/presentacion/arquitectura-del-tp.pdf) (PDF, 30 diapositivas).

<details>
<summary>Fases del proyecto</summary>

| Fase | Contenido | Estado |
|---|---|---|
| 1. Ingesta | Recorridos de BA Data y clima de Open-Meteo a Postgres (Neon), programado con GitHub Actions o Airflow | ✅ |
| 2. EDA | Estacionalidad, efecto lluvia, estaciones que se vacían o se llenan | ✅ |
| 3. Features | Modelos dbt: staging, intermediate, marts, con tests anti-leakage | ✅ |
| 4. Modelado | Baselines, XGBoost, validación temporal, MLflow | ✅ |
| 5. Serving | FastAPI en Docker | ✅ |
| 6. Dashboard | Streamlit | ✅ |
| 7. Próximos días | Modelo por día y hora con el pronóstico del clima, pronóstico a 7 días en el dashboard | ✅ |

</details>

## La pregunta y los datos

El target es la **demanda por estación y hora**: salidas (bicis que se retiran) y llegadas (bicis que se devuelven), con horizonte de 1 a 3 horas. El flujo neto (llegadas − salidas) indica qué estaciones se van a vaciar o llenar, que es lo que importa para redistribuir bicis.

- **Recorridos históricos:** dataset [`bicicletas-publicas`](https://data.buenosaires.gob.ar/dataset/bicicletas-publicas) de BA Data, un archivo por año con cada recorrido (unos 3 millones por año). Sin credenciales.
- **Clima:** [Open-Meteo](https://open-meteo.com/), histórico horario (ERA5) y pronóstico, sin API key.

Los recorridos se publican por año, no en tiempo real, así que el modelo se evalúa con backtesting sobre la historia (validación temporal). El clima sí cambia todos los días, y permite además un pronóstico "del día siguiente" con calendario y clima pronosticado.

## Arquitectura

```
BA Data (recorridos, archivo anual) ──┐  día 3 de cada mes: recarga el año en curso y el anterior
Open-Meteo (clima) ───────────────────┤  cada hora: pronóstico y últimos 7 días
                                      ▼
          GitHub Actions (cron) ──► ecobici-ingest ──► Postgres en Neon (plan gratis)
                                                       raw.trips_hourly      salidas y llegadas por estación y hora
                                                       raw.station_information
                                                       raw.weather_hourly
```

- **Entra en 1 GB:** los recorridos se agregan por estación y hora al cargarlos (~1,5 M filas por año en vez de ~3 M recorridos con todas sus columnas). Con `--mode raw` se guardan también los recorridos individuales, para una base local sin límite.
- **Idempotente:** recargar un año reemplaza solo ese año, en una transacción. Si el archivo no tiene ninguna fila válida, no se toca lo que ya estaba.
- **Tolerante a cambios de formato:** los archivos cambian entre años (nombres de columnas, ids de estación `2` o `2BAEcobici`, separador `,` o `;`, duración en segundos o `H:M:S`). El cargador normaliza todo y descarta filas sin fecha o estación de origen, y recorridos de más de 24 h.
- **Estaciones:** nombre y coordenadas salen de los mismos recorridos.
- **Clima:** un dato histórico nunca se pisa con un pronóstico.

Detalles y límites del plan gratis: [docs/ingesta-gratis.md](docs/ingesta-gratis.md).

## Cargar los datos

Con la ingesta en GitHub Actions, todo se dispara desde la pestaña **Actions → Ingesta → Run workflow**. Para la carga inicial:

1. `weather-archive` con `start` = `2024-01-01` y `end` = ayer.
2. `trips` con `year` = `2024`, y de nuevo con `2025` (y `2026` si ya está publicado).

Lo mismo desde una terminal:

```bash
pip install -e .
export ECOBICI_DB_DSN=postgresql://...      # Neon o el Postgres local
ecobici-ingest weather-archive --start 2024-01-01 --end 2026-12-06
ecobici-ingest trips --year 2024            # descarga de BA Data y agrega por hora
ecobici-ingest trips --year 2025 --file data/raw/recorridos-realizados-2025.zip
```

EDA:

```bash
pip install -e ".[analysis]"
jupyter lab notebooks/01_eda.ipynb
```

## Features (dbt)

`dbt/` arma, sobre las tablas `raw.*`, la tabla de entrenamiento `marts.fct_demand_features`: una fila por estación y hora de origen *t*, con todo lo que se sabe al terminar esa hora y, como targets, las salidas y llegadas de *t+1*, *t+2* y *t+3*.

```
raw.trips_hourly ─► stg_trips_hourly ─► int_station_hours ─┐   grilla completa estación × hora (ceros explícitos)
raw.weather_hourly ─► stg_weather ─────────────────────────┼─► fct_demand_features
seeds/feriados_ar ─► stg_feriados ─► int_calendar ──────────┤   lags, promedios móviles, misma hora ayer
raw.station_information ─► stg_stations ───────────────────┘   y la semana pasada, calendario, clima
```

- **Sin leakage:** todas las features usan horas ≤ *t*. La única excepción es el clima de las horas objetivo, que en el backtest es el observado (pronóstico perfecto) y en producción es el pronóstico de Open-Meteo. El test `assert_features_aligned_in_time` verifica, sobre una muestra, que cada lag y cada target coincidan con la hora que dicen representar (si se corre un lag una hora, falla).
- **Conservación:** `assert_grid_preserves_totals` comprueba que la grilla no inventa ni pierde recorridos.
- **Todo como vistas:** una tabla de features de ~7 M filas no entra en 1 GB, así que el costo se paga al leer, una vez por entrenamiento.
- **Feriados:** seed generado con la librería `holidays` (Argentina, 2020–2027).

```bash
pip install -e ".[dbt]"
ECOBICI_DB_DSN=postgresql://... ./scripts/dbt.sh build   # modelos + tests
```

En GitHub Actions corre solo después de cada recarga de recorridos, o a mano con la task `dbt`. El CI lo prueba en cada PR contra un Postgres con datos sintéticos.

## Modelo

Seis modelos XGBoost (salidas y llegadas, a 1, 2 y 3 horas), objetivo Poisson porque el target es un conteo, comparados contra tres baselines:

- **Persistencia:** lo que pasó en la última hora.
- **Misma hora la semana pasada.**
- **Promedio histórico** por estación, tipo de día (hábil, fin de semana, feriado) y hora. Es el baseline más difícil de ganar, y también entra al modelo como feature.

**Validación temporal:** los últimos 3 meses completos son folds de test. Cada mes se predice con un modelo entrenado solo con datos anteriores (y cortado `h` horas antes, porque el target de la fila `t` es `t+h`). El promedio histórico también se recalcula por fold. Nunca se entrena con datos posteriores a los que se evalúan.

**Por qué DuckDB:** el plan gratis de Neon permite 5 GB de egress por mes, y bajar la tabla de features ya armada (varios millones de filas por hora y estación) se lo comería. El entrenamiento baja solo las tablas crudas (~150 MB) y arma las features con **el mismo proyecto dbt** sobre DuckDB, dentro del runner. El CI verifica que los dos motores den lo mismo.

```
Neon (raw.*) ──COPY──► DuckDB ──dbt build --target duckdb──► fct_demand_features
                                                               │
                         backtest (baselines vs XGBoost) ◄─────┤
                         modelo final ──► MLflow (registro "ecobici-demanda")
```

Corre en GitHub Actions el día 4 de cada mes, o a mano desde Actions → Entrenamiento. Antes de entrenar actualiza los recorridos y el clima en Neon, así que alcanza con correrlo una vez por mes aunque GitHub demore o saltee los crons de Ingesta (pasa: el horario termina corriendo cada varias horas). La tabla de métricas queda en el resumen de la corrida; el reporte, el modelo y la base de MLflow se bajan como artifact.

```bash
pip install -e ".[train]"
ECOBICI_DB_DSN=postgresql://... ecobici-train export   # Postgres -> data/ecobici.duckdb
ECOBICI_DB_DSN=postgresql://... ./scripts/dbt.sh build --target duckdb
ecobici-train fit                                      # artifacts/metrics.md, artifacts/model/
mlflow ui                                              # experimentos y modelo registrado
```

Para entrar en el tiempo de un runner gratis, el XGBoost entrena con los últimos 12 meses (submuestreados a 1,5 M filas); el promedio histórico usa toda la historia. El modelo final usa la cantidad de árboles promedio que eligió el early stopping en el backtest, y se entrena con todos los datos. El bundle (`artifacts/model/`) guarda los boosters, los promedios históricos y el orden de las categorías de estación, y se carga sin MLflow con `DemandPredictor` (es lo que va a usar la API).

### Resultados

Corrida del 10/12/2026 sobre 9,8 M filas (416 estaciones, enero de 2024 a noviembre de 2026). Backtest con 3 folds mensuales (septiembre, octubre y noviembre de 2026); MAE en bicis por estación y hora, promedio de los folds. En negrita, el mejor.

| Target | Horizonte | Persistencia | Misma hora sem. pasada | Promedio histórico | XGBoost | Mejora vs prom. hist. |
|---|---|---|---|---|---|---|
| Salidas | 1 h | 0.930 | 0.908 | 0.766 | **0.699** | +8.8% |
| Salidas | 2 h | 0.999 | 0.908 | 0.767 | **0.726** | +5.3% |
| Salidas | 3 h | 1.062 | 0.909 | 0.767 | **0.735** | +4.2% |
| Llegadas | 1 h | 0.913 | 0.886 | 0.753 | **0.712** | +5.5% |
| Llegadas | 2 h | 0.978 | 0.886 | 0.753 | **0.720** | +4.5% |
| Llegadas | 3 h | 1.037 | 0.887 | 0.754 | **0.725** | +3.8% |

- XGBoost le gana a los tres baselines en los seis targets y en cada fold.
- La ventaja es mayor a 1 hora (lo que pasó recién todavía dice mucho) y se achica a 3 horas, donde el patrón histórico de la estación pesa más.
- Persistencia es el peor baseline: la demanda por estación y hora es baja y ruidosa, así que copiar la última hora agrega ruido.
- El clima de las horas objetivo es el observado (un "pronóstico perfecto"). En producción se usaría el pronóstico de Open-Meteo, así que el error real sería algo mayor.
- Entrenamiento completo en GitHub Actions: 37 minutos.

### Próximos días

Los recorridos se publican una vez por mes, así que el modelo de 1 a 3 horas solo puede evaluarse sobre el pasado. Para pronosticar hacia adelante hay un segundo modelo (`ecobici.daily`) que no usa lo que pasó en las últimas horas: solo calendario (hora, día de la semana, feriados, mes), clima de la hora (en producción, el pronóstico de Open-Meteo), la ubicación de la estación, su promedio histórico para ese tipo de día y hora, y su nivel de uso en los 28 días previos al último dato.

- Backtest con los mismos folds mensuales. Para no hacer trampa, el nivel de cada estación se calcula con datos de al menos 14 días antes de la hora pronosticada, como pasaría en producción, y el MAE se reporta también por días desde el último dato.
- Lo entrena el mismo workflow Entrenamiento (`ecobici-train daily`), que publica el modelo junto con los datos del dashboard. Las métricas quedan en el resumen de la corrida.
- Resultados (corrida del 11/12/2026, folds de septiembre a noviembre de 2026, MAE en bicis por estación y hora):

| Target | Anticipación | Promedio histórico | XGBoost | Mejora |
|---|---|---|---|---|
| Salidas | 1 a 7 días | 0.766 | **0.738** | +3.7% |
| Llegadas | 1 a 7 días | 0.752 | **0.724** | +3.8% |
| Salidas | mes completo (1 a 31 días) | 0.766 | **0.753** | +1.8% |
| Llegadas | mes completo (1 a 31 días) | 0.753 | **0.740** | +1.7% |

  La ventaja se concentra en la primera semana, que es lo que muestra el dashboard, y se diluye a 3 o 4 semanas, cuando el nivel reciente de la estación ya no dice mucho. En noviembre XGBoost quedó algo por detrás del promedio histórico (0.819 contra 0.798 en salidas).
- Es menos preciso que el de 1 a 3 horas (no sabe si hoy la estación viene más cargada que de costumbre), pero sirve para cualquier día futuro con pronóstico del clima.

## API

FastAPI con el modelo de la última corrida de Entrenamiento. Documentación interactiva en `/docs`.

| Endpoint | Qué devuelve |
|---|---|
| `GET /health` | Estado, modelos cargados, hasta cuándo se entrenó y rango de datos |
| `GET /stations` | Estaciones con nombre y coordenadas |
| `GET /forecast?hour=...` | Salidas y llegadas pronosticadas a 1, 2 y 3 h para todas las estaciones |
| `GET /forecast/{station_id}?hour=...` | Lo mismo para una estación |

`hour` es la hora de origen (ISO 8601, por defecto la última con datos). Como los recorridos se publican con retraso, sirve también para el pasado: si los datos ya tienen lo que pasó en las horas pronosticadas, la respuesta lo incluye (`actual_departures`, `actual_arrivals`), así se puede comparar.

```text
GET /forecast/14?hour=2026-11-20T08:00:00-03:00   (valores ilustrativos)
{"station_id": "14", "origin_hour": "2026-11-20T11:00:00Z",
 "horizons": [{"hours_ahead": 1, "target_hour": "2026-11-20T12:00:00Z",
               "departures": 3.4, "arrivals": 2.9, "actual_departures": 4.0, "actual_arrivals": 3.0}, ...]}
```

**Sin gastar Neon:** la API lee las features del mismo archivo DuckDB del entrenamiento, con las mismas vistas dbt. Para una hora alcanza con 9 días de recorridos: las vistas crudas filtran por las variables de sesión `since`, `until` y `stations` antes de armar la grilla y las ventanas, y los límites de actividad de cada estación salen de toda la historia. El resultado es idéntico al del mart completo (verificado) y cada consulta tarda décimas de segundo.

**Imagen liviana:** el extra `api` instala solo DuckDB, pandas, XGBoost y FastAPI (sin dbt ni MLflow). El modelo y los datos se montan como volúmenes, así la misma imagen sirve cada modelo nuevo. El CI construye la imagen y la prueba en cada PR con un modelo entrenado sobre datos sintéticos.

```bash
./scripts/get_model.sh                                # último modelo y datos (requiere gh)
docker compose -f docker-compose.api.yml up --build   # http://127.0.0.1:8000/docs

# o sin Docker
pip install -e ".[api]"
ECOBICI_MODEL_DIR=artifacts/model DUCKDB_PATH=data/ecobici.duckdb ecobici-api
```

## Dashboard

Streamlit, en cuatro pestañas:

- **Próximos días:** pronóstico por hora de los próximos 7 días para toda la red y para cada estación, calculado al abrir la página con el pronóstico del clima de Open-Meteo (gratis, sin clave) y el modelo por día y hora.
- **Resultados:** MAE de XGBoost y de los tres baselines por target y horizonte, con la mejora sobre el promedio histórico.
- **Mapa:** las estaciones de Buenos Aires con el pronóstico de una hora elegida (tamaño y color según la demanda pronosticada) y, al pasar el mouse, lo que pasó de verdad.
- **Por estación:** serie horaria de lo real contra XGBoost y el promedio histórico, para los días elegidos del último mes evaluado.

**Gratis y sin credenciales:** el workflow Entrenamiento publica los datos del dashboard (unos pocos MB: métricas, predicciones vs. real del último mes del backtest, estaciones y el modelo de próximos días) en el release [`dashboard-latest`](../../releases/tag/dashboard-latest) del repo. El dashboard los baja de ahí, así que corre en [Streamlit Community Cloud](https://streamlit.io/cloud) sin base de datos ni secretos, y se actualiza solo con cada entrenamiento.

```bash
pip install -r dashboard/requirements.txt
streamlit run dashboard/streamlit_app.py                                      # datos del release
DASHBOARD_DATA=artifacts/dashboard streamlit run dashboard/streamlit_app.py   # datos locales
```

Publicado en [https://demanda-ecobici-95euftxkwwdw8gmnngoxmk.streamlit.app/](https://demanda-ecobici-95euftxkwwdw8gmnngoxmk.streamlit.app/). Para publicar otra copia: en Streamlit Community Cloud, *Create app* → este repo, rama `main`, archivo `dashboard/streamlit_app.py`.

## Alternativa: Airflow en Docker

Para quien tenga un servidor: `docker-compose.yml` levanta Postgres y Airflow 3 con los DAGs `ecobici_weather` (cada hora) y `ecobici_trips` (mensual). Ver [docs/oracle-vm.md](docs/oracle-vm.md).

```bash
cp .env.example .env
./scripts/generate_secrets.sh     # pegá la salida en .env
docker compose up -d --build      # Airflow en http://localhost:8080
```

## Desarrollo

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
ruff check . && ruff format --check .

# Tests de carga contra Postgres real
docker compose up -d postgres
ECOBICI_TEST_DB_DSN=postgresql://ecobici:<pass>@localhost:5432/ecobici pytest -m integration
```

## Opcional: feed en tiempo real

El repo incluye un cliente del feed GBFS de Ecobici (`ecobici-ingest status` / `info`), que da la disponibilidad de bicis en vivo. Necesita credenciales de la [API Transporte del GCBA](https://api-transporte.buenosaires.gob.ar/registro), que hoy no se están otorgando de forma confiable, así que no forma parte del pipeline principal.
