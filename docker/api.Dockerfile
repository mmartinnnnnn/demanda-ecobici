# API de pronóstico. El modelo y los datos no van en la imagen: se montan como volúmenes
# (artifacts/model y data/ecobici.duckdb), así la misma imagen sirve cada modelo nuevo.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ECOBICI_MODEL_DIR=/srv/model \
    DUCKDB_PATH=/srv/data/ecobici.duckdb \
    HOST=0.0.0.0 \
    PORT=8000

# libgomp: OpenMP para XGBoost.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install ".[api]"

RUN useradd --create-home --uid 10001 api
USER api

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD curl -fsS "http://127.0.0.1:${PORT}/health" || exit 1
CMD ["ecobici-api"]
