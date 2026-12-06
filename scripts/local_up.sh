#!/usr/bin/env bash
# Levanta PostgreSQL, espera a que acepte conexiones y aplica sql/*.sql.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

RESET=0
MIGRATE_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --reset) RESET=1 ;;
    --migrate-only) MIGRATE_ONLY=1 ;;
    *) echo "Uso: $0 [--reset] [--migrate-only]" >&2; exit 2 ;;
  esac
done

PG_USER="${POSTGRES_USER:-meteo}"
PG_DB="${POSTGRES_DB:-meteo}"

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: docker no está instalado o no está en PATH." >&2
  exit 1
fi

if [[ "$RESET" == "1" ]]; then
  echo "==> Borrando volumen de PostgreSQL"
  docker compose down -v
fi

if [[ "$MIGRATE_ONLY" == "0" ]]; then
  echo "==> Levantando postgres:16"
  docker compose up -d postgres
fi

echo "==> Esperando a que PostgreSQL acepte conexiones"
ready=0
for _ in $(seq 1 40); do
  if docker compose exec -T postgres pg_isready -U "$PG_USER" -d "$PG_DB" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
if [[ "$ready" != "1" ]]; then
  echo "ERROR: PostgreSQL no respondió en 40 s. Revisa 'docker compose logs postgres'." >&2
  exit 1
fi

echo "==> Aplicando migraciones"
for file in sql/*.sql; do
  echo "    - $file"
  docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U "$PG_USER" -d "$PG_DB" < "$file" >/dev/null
done

echo "==> Listo. DATABASE_URL=postgresql://${PG_USER}:${PG_USER}@localhost:5432/${PG_DB}"
