#!/usr/bin/env bash
# Destruye los recursos creados por aws_setup.sh.
# Uso: ./scripts/aws_teardown.sh [--yes]
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

for file in scripts/aws.env scripts/aws.outputs.env; do
  if [[ -f "$file" ]]; then
    # shellcheck disable=SC1090
    source "$file"
  fi
done

: "${AWS_REGION:=eu-west-1}"
: "${LAMBDA_NAME:=meteo-pipeline-api}"
: "${LAMBDA_ROLE_NAME:=meteo-pipeline-lambda}"
: "${SSM_PARAM:=/meteo-pipeline/aemet-api-key}"
: "${SNAPSHOT_PREFIX:=snapshots/}"
: "${BUDGET_NAME:=meteo-pipeline-monthly}"
: "${DELETE_OIDC_PROVIDER:=1}"

if [[ -z "${ACCOUNT_ID:-}" ]]; then
  ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"
fi
if [[ -z "${BUCKET:-}" ]]; then
  echo "ERROR: no hay BUCKET. Ejecuta antes aws_setup.sh o define BUCKET." >&2
  exit 1
fi

if [[ "${1:-}" != "--yes" ]]; then
  echo "Se van a BORRAR los recursos de meteo-pipeline en la cuenta $ACCOUNT_ID:"
  echo "  - Lambda $LAMBDA_NAME y su Function URL"
  echo "  - Log group /aws/lambda/$LAMBDA_NAME"
  echo "  - Bucket s3://$BUCKET (incluidas todas las versiones)"
  echo "  - Parámetro SSM $SSM_PARAM"
  echo "  - Roles IAM de la Lambda y de GitHub Actions"
  echo "  - Presupuesto $BUDGET_NAME"
  read -r -p "Escribe 'si' para continuar: " answer
  [[ "$answer" == "si" || "$answer" == "sí" || "$answer" == "yes" ]] || {
    echo "Cancelado."
    exit 1
  }
fi

echo "==> [1/8] Lambda y Function URL"
if aws lambda get-function --function-name "$LAMBDA_NAME" >/dev/null 2>&1; then
  aws lambda delete-function-url-config --function-name "$LAMBDA_NAME" >/dev/null 2>&1 || true
  aws lambda delete-function --function-name "$LAMBDA_NAME" >/dev/null
  echo "    Lambda eliminada."
else
  echo "    No existe."
fi

echo "==> [2/8] Log group"
aws logs delete-log-group --log-group-name "/aws/lambda/$LAMBDA_NAME" >/dev/null 2>&1 \
  && echo "    Eliminado." || echo "    No existe."

echo "==> [3/8] Roles IAM"
delete_role() {
  local role="$1" policy="$2"
  if aws iam get-role --role-name "$role" >/dev/null 2>&1; then
    aws iam delete-role-policy --role-name "$role" --policy-name "$policy" >/dev/null 2>&1 || true
    aws iam delete-role --role-name "$role"
    echo "    Eliminado $role"
  else
    echo "    No existe $role"
  fi
}
delete_role "$LAMBDA_ROLE_NAME" "meteo-pipeline-lambda"
delete_role "meteo-pipeline-github-deploy" "meteo-pipeline-deploy"
delete_role "meteo-pipeline-github-ingest" "meteo-pipeline-ingest"

echo "==> [4/8] Parámetro SSM"
aws ssm delete-parameter --name "$SSM_PARAM" >/dev/null 2>&1 \
  && echo "    Eliminado." || echo "    No existe."

echo "==> [5/8] Bucket S3 (vaciando versiones)"
if aws s3api head-bucket --bucket "$BUCKET" >/dev/null 2>&1; then
  if [[ -x "$ROOT_DIR/.venv/bin/python" ]] \
    && "$ROOT_DIR/.venv/bin/python" -c 'import boto3' >/dev/null 2>&1; then
    "$ROOT_DIR/.venv/bin/python" "$ROOT_DIR/scripts/empty_bucket.py" \
      --bucket "$BUCKET" --region "$AWS_REGION"
  else
    echo "    boto3 no disponible; usando AWS CLI."
    while :; do
      versions="$(aws s3api list-object-versions --bucket "$BUCKET" \
        --query 'Versions[].[Key,VersionId]' --output text 2>/dev/null || true)"
      markers="$(aws s3api list-object-versions --bucket "$BUCKET" \
        --query 'DeleteMarkers[].[Key,VersionId]' --output text 2>/dev/null || true)"
      [[ -z "$versions" && -z "$markers" ]] && break
      while read -r key version; do
        [[ -n "${key:-}" ]] && aws s3api delete-object \
          --bucket "$BUCKET" --key "$key" --version-id "$version" >/dev/null
      done <<< "$versions"
      while read -r key version; do
        [[ -n "${key:-}" ]] && aws s3api delete-object \
          --bucket "$BUCKET" --key "$key" --version-id "$version" >/dev/null
      done <<< "$markers"
    done
  fi
  aws s3api delete-bucket --bucket "$BUCKET"
  echo "    Bucket eliminado."
else
  echo "    No existe."
fi

echo "==> [6/8] Presupuesto"
aws budgets delete-budget --account-id "$ACCOUNT_ID" --budget-name "$BUDGET_NAME" >/dev/null 2>&1 \
  && echo "    Eliminado." || echo "    No existe."

echo "==> [7/8] Proveedor OIDC de GitHub"
if [[ "$DELETE_OIDC_PROVIDER" == "1" ]]; then
  OIDC_ARN="arn:aws:iam::${ACCOUNT_ID}:oidc-provider/token.actions.githubusercontent.com"
  if aws iam get-open-id-connect-provider --open-id-connect-provider-arn "$OIDC_ARN" >/dev/null 2>&1; then
    aws iam delete-open-id-connect-provider --open-id-connect-provider-arn "$OIDC_ARN"
    echo "    Eliminado."
  else
    echo "    No existe."
  fi
else
  echo "    Conservado (DELETE_OIDC_PROVIDER=0)."
fi

echo "==> [8/8] Fichero de salidas"
rm -f "$ROOT_DIR/scripts/aws.outputs.env"
echo "    Eliminado scripts/aws.outputs.env"

cat <<EOF

Teardown completado. Recuerda:
  - Borrar los secretos/variables del repositorio en GitHub si ya no los usas.
  - Revisar Billing > Cost Explorer dentro de 24 h (los cargos tardan en aparecer).
EOF
