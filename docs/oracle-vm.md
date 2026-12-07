# Levantar la ingesta en una VM gratis de Oracle Cloud

Objetivo: una VM que corra Postgres y Airflow 24/7 y guarde el estado de las estaciones cada 5 minutos.

## 1. Crear la cuenta y la VM

1. Creá una cuenta en Oracle Cloud (plan Always Free). Te piden tarjeta para verificar identidad; no cobran mientras uses recursos Always Free.
2. Elegí como *home region* una cercana (por ejemplo São Paulo o Santiago). No se puede cambiar después.
3. Compute → Instances → Create instance:
   - **Image:** Ubuntu 24.04 (aarch64).
   - **Shape:** `VM.Standard.A1.Flex`, 2 OCPU y 12 GB de RAM (el máximo gratis).
   - **Boot volume:** 50 GB.
   - **SSH key:** subí tu clave pública (`~/.ssh/id_ed25519.pub`).
4. Si aparece *"Out of host capacity"*, probá otro availability domain o reintentá más tarde.

No abras puertos extra en la Security List: alcanza con el 22 (SSH), que viene abierto por defecto.

## 2. Instalar Docker

```bash
ssh ubuntu@<IP_DE_LA_VM>
sudo apt-get update && sudo apt-get install -y ca-certificates curl git
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker ubuntu
exit   # volvé a entrar para que tome el grupo docker
```

## 3. Clonar y configurar

El repo es privado. Lo más simple es una *deploy key* de solo lectura:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/demanda-ecobici -N ""
cat ~/.ssh/demanda-ecobici.pub
# En GitHub: repo → Settings → Deploy keys → Add key (sin permiso de escritura)
cat >> ~/.ssh/config <<'EOF'
Host github-ecobici
  HostName github.com
  IdentityFile ~/.ssh/demanda-ecobici
EOF
git clone git@github-ecobici:<TU_USUARIO>/demanda-ecobici.git
cd demanda-ecobici
cp .env.example .env
./scripts/generate_secrets.sh   # pegá la salida en .env
nano .env                       # BA_CLIENT_ID/SECRET son opcionales (solo feed GBFS)
chmod 600 .env
```

## 4. Levantar

```bash
docker compose up -d --build
docker compose ps        # todos "healthy"; airflow-init termina con "exited (0)"
```

Para ver la UI de Airflow desde tu máquina, abrí un túnel SSH (el puerto no está expuesto a internet):

```bash
ssh -L 8080:localhost:8080 ubuntu@<IP_DE_LA_VM>
# y abrí http://localhost:8080 (usuario y contraseña de AIRFLOW_ADMIN_* en .env)
```

## 5. Verificar que guarda datos

```bash
docker compose exec postgres psql -U airflow -d ecobici -c \
  "select feed, count(*), max(finished_at) from raw.ingestion_runs group by feed"
docker compose exec postgres psql -U airflow -d ecobici -c \
  "select count(*), count(distinct station_id), max(last_reported) from raw.station_status"
```

## 6. Backup diario

```bash
crontab -e
# agregá:
15 3 * * * cd ~/demanda-ecobici && ./scripts/backup_postgres.sh >> backups/backup.log 2>&1
```

Los dumps quedan en `backups/` (se conservan 14). Para tener una copia fuera de la VM, bajalos de vez en cuando con `scp` o subilos al Object Storage gratis de Oracle.

## Notas

- Oracle puede reclamar VMs Always Free que pasen 7 días casi ociosas (CPU, red y memoria por debajo del 20%). Con Airflow y Postgres corriendo la memoria suele quedar por encima del umbral; si te llega un aviso, es por esto.
- Para actualizar el código: `git pull && docker compose up -d --build`.
