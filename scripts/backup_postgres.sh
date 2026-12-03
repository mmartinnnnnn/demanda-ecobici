#!/usr/bin/env bash
# Backup diario de la base ecobici. Pensado para cron en la VM:
#   15 3 * * * cd ~/demanda-ecobici && ./scripts/backup_postgres.sh >> backups/backup.log 2>&1
# Guarda dumps comprimidos en backups/ y conserva los últimos 14.
set -euo pipefail

cd "$(dirname "$0")/.."
mkdir -p backups
stamp=$(date -u +%Y%m%dT%H%M%SZ)
out="backups/ecobici_${stamp}.dump"

docker compose exec -T postgres pg_dump -U airflow -d ecobici -Fc > "${out}.tmp"
mv "${out}.tmp" "${out}"
echo "$(date -u +%FT%TZ) backup ok: ${out} ($(du -h "${out}" | cut -f1))"

ls -1t backups/ecobici_*.dump | tail -n +15 | xargs -r rm --
