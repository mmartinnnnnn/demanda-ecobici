#!/bin/bash
# Crea la base y el usuario de la aplicación al iniciar Postgres por primera vez.
# La base de Airflow la crea la imagen oficial a partir de POSTGRES_DB.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v app_password="$ECOBICI_DB_PASSWORD" <<-'EOSQL'
	CREATE ROLE ecobici LOGIN PASSWORD :'app_password';
	CREATE DATABASE ecobici OWNER ecobici;
EOSQL
