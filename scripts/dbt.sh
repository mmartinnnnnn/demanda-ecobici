#!/usr/bin/env bash
# Corre dbt contra la base de ECOBICI_DB_DSN. Uso: scripts/dbt.sh build
# Separa el DSN en las variables PG* que lee dbt/profiles.yml, sin imprimirlas.
set -euo pipefail

: "${ECOBICI_DB_DSN:?Falta ECOBICI_DB_DSN}"
eval "$(python3 - <<'PY'
import os, shlex
from urllib.parse import parse_qs, unquote, urlparse

u = urlparse(os.environ["ECOBICI_DB_DSN"])
q = parse_qs(u.query)
env = {
    "PGHOST": u.hostname or "",
    "PGPORT": str(u.port or 5432),
    "PGUSER": unquote(u.username or ""),
    "PGPASSWORD": unquote(u.password or ""),
    "PGDATABASE": (u.path or "/").lstrip("/"),
    "PGSSLMODE": q.get("sslmode", ["prefer"])[0],
}
for k, v in env.items():
    print(f"export {k}={shlex.quote(v)}")
PY
)"

cd "$(dirname "$0")/../dbt"
exec dbt "$@" --profiles-dir .
