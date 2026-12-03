#!/usr/bin/env bash
# Imprime valores aleatorios para pegar en .env (no escribe ningún archivo).
set -euo pipefail

fernet=$(python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())')

echo "AIRFLOW_DB_PASSWORD=$(openssl rand -hex 24)"
echo "ECOBICI_DB_PASSWORD=$(openssl rand -hex 24)"
echo "AIRFLOW_FERNET_KEY=${fernet}"
echo "AIRFLOW_JWT_SECRET=$(openssl rand -hex 32)"
echo "AIRFLOW_ADMIN_PASSWORD=$(openssl rand -base64 18)"
