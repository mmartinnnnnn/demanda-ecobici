# Ingesta 100% gratis: GitHub Actions + Neon

No hace falta ninguna máquina prendida. GitHub Actions corre `ecobici-ingest` cada 15 minutos y guarda los datos en una base Postgres gratuita de Neon.

| Pieza | Plan gratis | Cómo lo usamos |
|---|---|---|
| GitHub Actions | Sin límite en repos **públicos** (runners estándar) | `.github/workflows/ingest.yml`: estado de estaciones cada 15 min, clima cada hora, info de estaciones una vez por día |
| Neon (Postgres) | 1 GB de almacenamiento y 100 CU-horas de cómputo por mes, por proyecto | Base `ecobici` con el mismo esquema que el Postgres local |

## Cuánto dura el plan gratis

- **Almacenamiento:** medido con 400 estaciones y un snapshot cada 15 minutos, un día ocupa unos 5 MB (tabla e índices). 1 GB alcanza para **unos 6 meses** en el peor caso. Neon no borra nada si se llena: solo rechaza escrituras nuevas hasta liberar espacio.
- **Cómputo:** Neon apaga la base tras 5 minutos sin uso. Con una corrida cada 15 minutos queda prendida aproximadamente un tercio del tiempo, unas 60 CU-horas por mes con el tamaño mínimo (0,25 CU), dentro de las 100 gratis. Por eso no conviene bajar a 5 minutos: la base no llegaría a apagarse nunca y se pasaría del límite.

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

En el repo: **Settings → Secrets and variables → Actions → New repository secret**. Creá tres:

| Nombre | Valor |
|---|---|
| `ECOBICI_DB_DSN` | el connection string de Neon |
| `BA_CLIENT_ID` | el `client_id` que te mandó la API Transporte |
| `BA_CLIENT_SECRET` | el `client_secret` |

GitHub oculta estos valores en los logs y no se los pasa a workflows disparados desde forks.

### 3. Primera corrida

1. Pestaña **Actions → Ingesta → Run workflow**, con `todo`.
2. Si termina en verde, ya hay datos. Desde ahí corre sola cada 15 minutos.
3. Si falla, abrí el paso en rojo: el mensaje dice qué variable falta o qué devolvió la API (sin mostrar credenciales).

Mientras no lleguen las claves de la API Transporte, podés probar solo el clima con `weather-forecast`: eso valida la conexión con Neon.

### 4. Ver los datos

En Neon, **SQL Editor**:

```sql
SELECT feed, count(*), max(finished_at) FROM raw.ingestion_runs GROUP BY feed;
SELECT count(*), count(DISTINCT station_id), max(last_reported) FROM raw.station_status;
SELECT pg_size_pretty(pg_database_size('ecobici'));
```

## Limitaciones conocidas

- **Demoras:** GitHub no garantiza el horario de los workflows programados. Es normal que una corrida se atrase unos minutos o, en momentos de mucha carga, que se saltee. Los huecos quedan registrados en `raw.ingestion_runs` y el modelo trabaja con datos re-muestreados a 15 minutos, así que no es grave.
- **60 días sin actividad:** en repos públicos GitHub desactiva los workflows programados si el repo pasa 60 días sin commits. Te avisa por mail y se reactivan con un clic en la pestaña Actions.
- **IP de los runners:** los runners de GitHub corren fuera de Argentina. Si la API del GCBA bloqueara IPs extranjeras, la primera corrida lo va a mostrar (error de conexión o HTTP 403).
