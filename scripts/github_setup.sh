#!/usr/bin/env bash
# Configura secretos, variables y el entorno "production" del repositorio
# usando GitHub CLI. Requiere: gh auth login y permisos de admin en el repo.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

for file in scripts/aws.env scripts/aws.outputs.env; do
  if [[ -f "$file" ]]; then
    # shellcheck disable=SC1090
    source "$file"
  fi
done

: "${GITHUB_OWNER:?Falta GITHUB_OWNER}"
: "${GITHUB_REPO:?Falta GITHUB_REPO}"
: "${AWS_REGION:?Falta AWS_REGION}"
: "${LAMBDA_NAME:?Falta LAMBDA_NAME}"
: "${BUCKET:?Falta BUCKET}"
: "${SNAPSHOT_PREFIX:=snapshots/}"
: "${SSM_PARAM:=/meteo-pipeline/aemet-api-key}"
: "${GITHUB_DEPLOY_ROLE_ARN:?Falta GITHUB_DEPLOY_ROLE_ARN (ejecuta aws_setup.sh)}"
: "${GITHUB_INGEST_ROLE_ARN:?Falta GITHUB_INGEST_ROLE_ARN (ejecuta aws_setup.sh)}"

REPO="$GITHUB_OWNER/$GITHUB_REPO"

if ! command -v gh >/dev/null 2>&1; then
  echo "ERROR: instala GitHub CLI (https://cli.github.com/) y ejecuta 'gh auth login'." >&2
  exit 1
fi
if ! gh auth status >/dev/null 2>&1; then
  echo "ERROR: 'gh auth login' no está hecho." >&2
  exit 1
fi

echo "==> Secretos del repositorio $REPO"
gh secret set AWS_DEPLOY_ROLE_ARN --repo "$REPO" --body "$GITHUB_DEPLOY_ROLE_ARN"
gh secret set AWS_INGEST_ROLE_ARN --repo "$REPO" --body "$GITHUB_INGEST_ROLE_ARN"
if [[ -n "${AEMET_API_KEY:-}" ]]; then
  gh secret set AEMET_API_KEY --repo "$REPO" --body "$AEMET_API_KEY"
  echo "    AEMET_API_KEY configurada."
else
  echo "    AEMET_API_KEY vacía: la ingesta usará Open-Meteo."
fi

echo "==> Variables del repositorio"
gh variable set AWS_REGION --repo "$REPO" --body "$AWS_REGION"
gh variable set LAMBDA_NAME --repo "$REPO" --body "$LAMBDA_NAME"
gh variable set SNAPSHOT_BUCKET --repo "$REPO" --body "$BUCKET"
gh variable set SNAPSHOT_PREFIX --repo "$REPO" --body "$SNAPSHOT_PREFIX"
gh variable set AEMET_PARAM_NAME --repo "$REPO" --body "$SSM_PARAM"

echo "==> Entorno 'production'"
gh api --method PUT "repos/$REPO/environments/production" >/dev/null 2>&1 || true

cat <<EOF

Configuración de GitHub completada.

ACCIÓN MANUAL OBLIGATORIA (aprobación del deploy):
  https://github.com/$REPO/settings/environments
  -> production -> Required reviewers -> añádete a ti mismo.

Después:
  gh workflow run ingest.yml --repo "$REPO"
EOF
