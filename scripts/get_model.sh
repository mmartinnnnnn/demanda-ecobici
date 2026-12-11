#!/usr/bin/env bash
# Baja el modelo y los datos de la última corrida exitosa del workflow Entrenamiento:
#   artifacts/model/      bundle del modelo (lo que carga la API)
#   data/ecobici.duckdb   tablas crudas y vistas dbt (features)
# Requiere la CLI de GitHub (gh) con sesión iniciada. Uso: scripts/get_model.sh [owner/repo]
set -euo pipefail

repo="${1:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}"
run_id=$(gh run list -R "$repo" --workflow train.yml --status success --limit 1 \
  --json databaseId -q '.[0].databaseId')
if [ -z "$run_id" ]; then
  echo "No hay corridas exitosas de Entrenamiento en $repo" >&2
  exit 1
fi
number=$(gh run view -R "$repo" "$run_id" --json number -q .number)
echo "Corrida $number ($run_id)"

cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
gh run download -R "$repo" "$run_id" -n "modelo-$number" -D "$tmp/modelo"
gh run download -R "$repo" "$run_id" -n "datos-api-$number" -D "$tmp/datos"

rm -rf artifacts/model
mkdir -p artifacts data
cp -r "$tmp/modelo/artifacts/model" artifacts/model
cp "$tmp/datos/ecobici.duckdb" data/ecobici.duckdb
echo "Listo: artifacts/model y data/ecobici.duckdb"
