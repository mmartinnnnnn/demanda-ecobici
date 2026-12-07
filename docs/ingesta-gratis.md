# Ingesta 100% gratis: GitHub Actions + Neon

No hace falta ninguna máquina prendida. GitHub Actions corre `ecobici-ingest` y guarda los datos en una base Postgres gratuita de Neon. Solo usa fuentes públicas sin credenciales: recorridos de BA Data y clima de Open-Meteo.

| Pieza | Plan gratis | Cómo lo usamos |
|---|---|---|
| GitHub Actions | Sin límite en repos **públicos** (runners estándar) | `.github/workflows/ingest.yml`: clima cada hora, recarga mensual de recorridos y cargas manuales |
| Neon (Postgres) | 1 GB de almacenamiento y 100 CU-horas de cómputo por mes, por proyecto | Base `ecobici` con el mismo esquema que el Postgres local |

## Cuánto dura el plan gratis

- **Almacenamiento:** los recorridos se guardan agregados por estación y hora (`raw.trips_hourly`), unos 1,5 millones de filas por año, del orden de 150 MB con índices. Dos o tres años de historia más el clima entran holgados en 1 GB. Neon no borra nada si se llena: solo rechaza escrituras nuevas.
- **Cómputo:** Neon apaga la base tras 5 minutos sin uso. Con una corrida de clima por hora queda prendida menos de un 15 % del tiempo, muy por debajo de las 100 CU-horas gratis.
- **Actions:** gratis sin límite en repos públicos. La carga de un año de recorridos tarda unos minutos (descarga de ~100 MB y agregado).

## Paso a paso

### 1. Neon

1. Entrá a [neon.com](https://neon.com) y registrate con tu cuenta de GitHub (plan Free).
2. Creá un proyecto:
   - **Name:** `demanda-ecobici`
   - **Postgres version:** la que venga por defecto
   - **Region:** AWS São Paulo (`sa-east-1`) si aparece; si no, la más cercana.
   - **Database name:** `ecobici`
3. En el panel del proyecto tocá **Connect** y copiá el *connection string*. Tiene esta forma:
   `postgresql://usuario:contraseña@ep-xxxx.sa-east-1.aws.neon.tech/ecobici?sslmode=require`
   No lo pegues en ningún chat ni archivo del repo.

### 2. Secrets en GitHub

En el repo: **Settings → Secrets and variables → Actions → New repository secret**:

| Nombre | Valor |
|---|---|
| `ECOBICI_DB_DSN` | el connection string de Neon |

GitHub oculta estos valores en los logs y no se los pasa a workflows disparados desde forks.

### 3. Carga inicial

En **Actions → Ingesta → Run workflow**, una corrida por línea:

| task | parámetros |
|---|---|
| `weather-archive` | `start` = `2024-01-01`, `end` = ayer |
| `trips` | `year` = `2024` |
| `trips` | `year` = `2025` |
| `trips` | `year` = `2026` (si ya está publicado; si no, falla con 404 y no pasa nada) |

Desde ahí el clima se actualiza solo cada hora y los recorridos el día 3 de cada mes. Si una corrida falla, abrí el paso en rojo: el mensaje dice qué pasó.

### 4. Ver los datos

En Neon, **SQL Editor**:

```sql
SELECT source_year, count(*), sum(departures), count(DISTINCT station_id)
FROM raw.trips_hourly GROUP BY 1 ORDER BY 1;
SELECT count(*), min(ts), max(ts) FROM raw.weather_hourly;
SELECT pg_size_pretty(pg_database_size('ecobici'));
```

## Limitaciones conocidas

- **Demoras:** GitHub no garantiza el horario de los workflows programados. Una corrida de clima atrasada o salteada no deja huecos: cada corrida trae también los últimos 7 días.
- **60 días sin actividad:** en repos públicos GitHub desactiva los workflows programados si el repo pasa 60 días sin commits. Te avisa por mail y se reactivan con un clic en la pestaña Actions.
