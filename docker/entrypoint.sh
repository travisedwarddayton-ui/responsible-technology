#!/usr/bin/env bash
# Virtual Marker single-container entrypoint.
# Responsibilities (run once per container start, BEFORE exec'ing supervisord):
#   1. Ensure the /var/lib/vm subdirs exist with correct ownership.
#   2. If PGDATA is empty, initdb + write postgresql.conf + pg_hba.conf.
#   3. Exec supervisord (PID 1 via tini, so signals propagate).
set -euo pipefail

VM_ROOT=/var/lib/vm
PG_BIN=/usr/lib/postgresql/16/bin

# Helper: run a command as the postgres user.
# Uses `su -s /bin/bash postgres -c "<cmd>"`; gosu/runuser aren't in the
# nvidia/cuda base image and pulling them in just to switch UID is wasted bytes.
as_postgres() {
  su -s /bin/bash postgres -c "$1"
}

mkdir -p "$VM_ROOT/pg" "$VM_ROOT/falkord" "$VM_ROOT/dragonfly" /var/log/vm /var/run/postgresql
chown -R postgres:postgres "$VM_ROOT/pg" /var/run/postgresql
chmod 700 "$VM_ROOT/pg"

if [ ! -f "$VM_ROOT/pg/PG_VERSION" ]; then
  echo "[entrypoint] empty PGDATA → initdb"
  as_postgres "$PG_BIN/initdb \
      --pgdata=$VM_ROOT/pg \
      --auth=trust --auth-local=trust --auth-host=trust \
      --username=postgres --encoding=UTF8 --locale=C.UTF-8"

  # Tune for single-host dev: keep listen 127.0.0.1 only; trust local
  # inside the container (we are the only consumer); leave shared_buffers
  # at default — RT's workload is light writes.
  cat >> "$VM_ROOT/pg/postgresql.conf" <<EOF

# vm single-container overrides
listen_addresses = '127.0.0.1'
unix_socket_directories = '/var/run/postgresql'
log_min_messages = warning
log_timezone = 'UTC'
EOF

  # pg_hba — trust for local (the container is the security boundary).
  cat > "$VM_ROOT/pg/pg_hba.conf" <<'EOF'
local   all   all                trust
host    all   all   127.0.0.1/32 trust
host    all   all   ::1/128      trust
EOF

  # One-shot temp postgres for role + db creation.
  as_postgres "$PG_BIN/pg_ctl -D $VM_ROOT/pg -w start"
  as_postgres "$PG_BIN/psql -d postgres <<'SQL'
CREATE ROLE vm     LOGIN PASSWORD 'vm'     SUPERUSER;
CREATE ROLE vm_app LOGIN PASSWORD 'vm_app' NOSUPERUSER NOBYPASSRLS;
CREATE DATABASE vm          OWNER vm;
CREATE DATABASE vm_platform OWNER vm;
GRANT CONNECT ON DATABASE vm          TO vm_app;
GRANT CONNECT ON DATABASE vm_platform TO vm_app;
SQL"
  as_postgres "$PG_BIN/pg_ctl -D $VM_ROOT/pg -w stop"
  echo "[entrypoint] postgres initialized with vm + vm_app roles"
else
  echo "[entrypoint] re-using existing PGDATA at $VM_ROOT/pg"
fi

# Falkord + dragonfly need write access to their dirs (they run as root inside
# the container — the container itself is the security boundary).
chown -R root:root "$VM_ROOT/falkord" "$VM_ROOT/dragonfly"

# Required runtime env. Defaults reproduce the multi-container values we
# proved working today (Qwen3.6-27B Q4_K_M at 99 layers, 131K ctx).
export MODEL_FILE="${MODEL_FILE:-Qwen3.6-27B-Q4_K_M.gguf}"
export LLAMA_NGL="${LLAMA_NGL:-99}"
export LLAMA_CTX="${LLAMA_CTX:-131072}"

echo "[entrypoint] handing off to supervisord (MODEL_FILE=$MODEL_FILE NGL=$LLAMA_NGL CTX=$LLAMA_CTX)"
exec /usr/bin/supervisord -c /etc/supervisor/supervisord.conf
