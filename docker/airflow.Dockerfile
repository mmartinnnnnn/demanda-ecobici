ARG AIRFLOW_VERSION=3.4.0
FROM apache/airflow:${AIRFLOW_VERSION}

# Instala el paquete del proyecto dentro de la imagen de Airflow.
COPY --chown=airflow:root pyproject.toml README.md /opt/ecobici/
COPY --chown=airflow:root src /opt/ecobici/src
RUN pip install --no-cache-dir /opt/ecobici
