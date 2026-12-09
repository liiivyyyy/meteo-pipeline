#!/usr/bin/env bash
# Crea la infraestructura mínima de AWS para meteo-pipeline.
# Es idempotente: se puede ejecutar varias veces.
#
# Requisitos: AWS CLI v2 configurado con un usuario/rol administrador,
# Docker o Python 3.12 (para empaquetar la Lambda) y un correo para Budgets.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

ENV_FILE="${AWS_ENV_FILE:-$ROOT_DIR/scripts/aws.env}"
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

: "${AWS_REGION:=eu-west-1}"
: "${BUDGET_AMOUNT:=1}"
: "${BUDGET_NAME:=meteo-pipeline-monthly}"
: "${LAMBDA_NAME:=meteo-pipeline-api}"
: "${LAMBDA_ROLE_NAME:=meteo-pipeline-lambda}"
: "${LAMBDA_MEMORY_MB:=256}"
: "${LAMBDA_TIMEOUT:=10}"
: "${SNAPSHOT_PREFIX:=snapshots/}"
: "${LOG_RETENTION_DAYS:=7}"
: "${SSM_PARAM:=/meteo-pipeline/aemet-api-key}"
: "${GITHUB_BRANCH:=main}"
: "${SETUP_GITHUB:=0}"
: "${EMULATOR:=0}"

: "${BUDGET_EMAIL:?Define BUDGET_EMAIL en scripts/aws.env}"
: "${GITHUB_OWNER:?Define GITHUB_OWNER en scripts/aws.env}"
: "${GITHUB_REPO:?Define GITHUB_REPO en scripts/aws.env}"

if ! command -v aws >/dev/null 2>&1; then
  echo "ERROR: instala AWS CLI v2 y configura credenciales ('aws configure')." >&2
  exit 1
fi

ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"
if [[ -z "${BUCKET:-}" ]]; then
  BUCKET="meteo-pipeline-$ACCOUNT_ID"
fi
GITHUB_REPO_FULL="$GITHUB_OWNER/$GITHUB_REPO"
LOG_GROUP="/aws/lambda/$LAMBDA_NAME"
SSM_PARAM_ARN="arn:aws:ssm:${AWS_REGION}:${ACCOUNT_ID}:parameter/${SSM_PARAM#/}"
LOG_GROUP_STREAM_ARN="arn:aws:logs:${AWS_REGION}:${ACCOUNT_ID}:log-group:${LOG_GROUP}:*"
FUNCTION_ARN="arn:aws:lambda:${AWS_REGION}:${ACCOUNT_ID}:function:${LAMBDA_NAME}"
LAMBDA_ROLE_ARN="arn:aws:iam::${ACCOUNT_ID}:role/${LAMBDA_ROLE_NAME}"
GITHUB_DEPLOY_ROLE_NAME="meteo-pipeline-github-deploy"
GITHUB_INGEST_ROLE_NAME="meteo-pipeline-github-ingest"
GITHUB_DEPLOY_ROLE_ARN="arn:aws:iam::${ACCOUNT_ID}:role/${GITHUB_DEPLOY_ROLE_NAME}"
GITHUB_INGEST_ROLE_ARN="arn:aws:iam::${ACCOUNT_ID}:role/${GITHUB_INGEST_ROLE_NAME}"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

render() {
  local template="$1" output="$2"
  shift 2
  local content
  content="$(cat "$template")"
  local pair key value
  for pair in "$@"; do
    key="${pair%%=*}"
    value="${pair#*=}"
    content="${content//__${key}__/$value}"
  done
  printf '%s\n' "$content" > "$output"
}

echo "==> Cuenta $ACCOUNT_ID, región $AWS_REGION"
echo "==> Bucket: $BUCKET"
echo "==> Lambda: $LAMBDA_NAME"

########################################
# 0. Presupuesto (antes de crear nada)
########################################
echo "==> [1/8] Presupuesto de ${BUDGET_AMOUNT} USD con alarma al 80 %"
render "$ROOT_DIR/infra/budgets/budget.json" "$TMP_DIR/budget.json" \
  "BUDGET_NAME=$BUDGET_NAME" "BUDGET_AMOUNT=$BUDGET_AMOUNT"
render "$ROOT_DIR/infra/budgets/notifications.json" "$TMP_DIR/notifications.json" \
  "EMAIL=$BUDGET_EMAIL"

if aws budgets describe-budget --account-id "$ACCOUNT_ID" --budget-name "$BUDGET_NAME" >/dev/null 2>&1; then
  echo "    Ya existe; no se modifica."
else
  aws budgets create-budget \
    --account-id "$ACCOUNT_ID" \
    --budget "file://$TMP_DIR/budget.json" \
    --notifications-with-subscribers "file://$TMP_DIR/notifications.json" >/dev/null
  echo "    Creado. Revisa el correo de confirmación de AWS Budgets."
fi

########################################
# 1. S3 privado, versionado y cifrado
########################################
echo "==> [2/8] Bucket S3 privado"
if aws s3api head-bucket --bucket "$BUCKET" >/dev/null 2>&1; then
  echo "    El bucket ya existe."
else
  if [[ "$AWS_REGION" == "us-east-1" ]]; then
    aws s3api create-bucket --bucket "$BUCKET" >/dev/null
  else
    aws s3api create-bucket \
      --bucket "$BUCKET" \
      --create-bucket-configuration "LocationConstraint=$AWS_REGION" >/dev/null
  fi
fi

aws s3api put-public-access-block \
  --bucket "$BUCKET" \
  --public-access-block-configuration \
  "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"

aws s3api put-bucket-versioning \
  --bucket "$BUCKET" \
  --versioning-configuration Status=Enabled

aws s3api put-bucket-encryption \
  --bucket "$BUCKET" \
  --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"},"BucketKeyEnabled":false}]}'

render "$ROOT_DIR/infra/iam/s3-bucket-policy.json" "$TMP_DIR/s3-policy.json" "BUCKET=$BUCKET"
aws s3api put-bucket-policy --bucket "$BUCKET" --policy "file://$TMP_DIR/s3-policy.json"

echo "    Política pública:"
aws s3api get-bucket-policy-status --bucket "$BUCKET" \
  --query 'PolicyStatus.IsPublic' --output text | sed 's/^/    IsPublic=/' || true

########################################
# 2. Parámetro SSM con la clave de AEMET
########################################
echo "==> [3/8] Parámetro SSM SecureString"
if [[ -n "${AEMET_API_KEY:-}" ]]; then
  aws ssm put-parameter \
    --name "$SSM_PARAM" \
    --type SecureString \
    --value "$AEMET_API_KEY" \
    --overwrite >/dev/null
  echo "    Guardado $SSM_PARAM"
elif aws ssm get-parameter --name "$SSM_PARAM" >/dev/null 2>&1; then
  echo "    $SSM_PARAM ya existe; no se sobrescribe."
else
  echo "    AVISO: AEMET_API_KEY vacía. La API usará snapshots de Open-Meteo."
fi

########################################
# 3. Log group con retención de 7 días
########################################
echo "==> [4/8] Log group $LOG_GROUP ($LOG_RETENTION_DAYS días)"
if ! aws logs describe-log-groups --log-group-name-prefix "$LOG_GROUP" \
  --query "logGroups[?logGroupName=='$LOG_GROUP'].logGroupName" --output text | grep -q .; then
  aws logs create-log-group --log-group-name "$LOG_GROUP"
fi
aws logs put-retention-policy \
  --log-group-name "$LOG_GROUP" \
  --retention-in-days "$LOG_RETENTION_DAYS" >/dev/null

########################################
# 4. Rol de la Lambda (mínimo privilegio)
########################################
echo "==> [5/8] Rol IAM de la Lambda"
render "$ROOT_DIR/infra/iam/lambda-trust-policy.json" "$TMP_DIR/lambda-trust.json"
render "$ROOT_DIR/infra/iam/lambda-policy.json" "$TMP_DIR/lambda-policy.json" \
  "BUCKET=$BUCKET" \
  "SSM_PARAM_ARN=$SSM_PARAM_ARN" \
  "LOG_GROUP_STREAM_ARN=$LOG_GROUP_STREAM_ARN"

if aws iam get-role --role-name "$LAMBDA_ROLE_NAME" >/dev/null 2>&1; then
  echo "    El rol ya existe."
else
  aws iam create-role \
    --role-name "$LAMBDA_ROLE_NAME" \
    --assume-role-policy-document "file://$TMP_DIR/lambda-trust.json" \
    --description "Rol de ejecución de la API meteo-pipeline" >/dev/null
  aws iam wait role-exists --role-name "$LAMBDA_ROLE_NAME"
fi
aws iam put-role-policy \
  --role-name "$LAMBDA_ROLE_NAME" \
  --policy-name "meteo-pipeline-lambda" \
  --policy-document "file://$TMP_DIR/lambda-policy.json"

# IAM es eventualmente consistente: Lambda puede rechazar el rol recién creado.
echo "    Esperando propagación de IAM (10 s)..."
sleep 10

########################################
# 5. Lambda + Function URL
########################################
echo "==> [6/8] Empaquetando y desplegando la Lambda"
if [[ "$EMULATOR" == "1" ]]; then
  "$ROOT_DIR/scripts/build_lambda_emulator.sh"
  LAMBDA_HANDLER="handler.handler"
  LAMBDA_ZIP="$ROOT_DIR/build/lambda-emulator.zip"
else
  "$ROOT_DIR/scripts/build_lambda.sh"
  LAMBDA_HANDLER="src.api.lambda_handler.handler"
  LAMBDA_ZIP="$ROOT_DIR/build/lambda.zip"
fi

LAMBDA_ENV="Variables={SNAPSHOT_BUCKET=$BUCKET,SNAPSHOT_PREFIX=$SNAPSHOT_PREFIX,AEMET_PARAM_NAME=$SSM_PARAM,APP_ENV=prod}"

if aws lambda get-function --function-name "$LAMBDA_NAME" >/dev/null 2>&1; then
  echo "    Actualizando código y configuración."
  aws lambda update-function-code \
    --function-name "$LAMBDA_NAME" \
    --zip-file "fileb://$LAMBDA_ZIP" >/dev/null
  aws lambda wait function-updated --function-name "$LAMBDA_NAME"
  aws lambda update-function-configuration \
    --function-name "$LAMBDA_NAME" \
    --runtime python3.12 \
    --handler "$LAMBDA_HANDLER" \
    --role "$LAMBDA_ROLE_ARN" \
    --timeout "$LAMBDA_TIMEOUT" \
    --memory-size "$LAMBDA_MEMORY_MB" \
    --environment "$LAMBDA_ENV" >/dev/null
  aws lambda wait function-updated --function-name "$LAMBDA_NAME"
else
  echo "    Creando función."
  aws lambda create-function \
    --function-name "$LAMBDA_NAME" \
    --runtime python3.12 \
    --handler "$LAMBDA_HANDLER" \
    --role "$LAMBDA_ROLE_ARN" \
    --zip-file "fileb://$LAMBDA_ZIP" \
    --timeout "$LAMBDA_TIMEOUT" \
    --memory-size "$LAMBDA_MEMORY_MB" \
    --environment "$LAMBDA_ENV" >/dev/null
  aws lambda wait function-active --function-name "$LAMBDA_NAME"
fi

if ! aws lambda get-function-url-config --function-name "$LAMBDA_NAME" >/dev/null 2>&1; then
  aws lambda create-function-url-config \
    --function-name "$LAMBDA_NAME" \
    --auth-type NONE >/dev/null
fi

# Una Function URL pública necesita DOS permisos: alcanzar la URL
# (`lambda:InvokeFunctionUrl`) e invocar la función detrás (`lambda:InvokeFunction`).
# AWS Emulator exige ambos de forma explícita; en AWS real el segundo es
# inocuo porque la condición lo limita a peticiones que llegan por la URL.
ensure_function_url_permission() {
  local statement="$1" action="$2"
  if aws lambda get-policy --function-name "$LAMBDA_NAME" \
    --query Policy --output text 2>/dev/null | grep -q "$statement"; then
    return
  fi
  aws lambda add-permission \
    --function-name "$LAMBDA_NAME" \
    --statement-id "$statement" \
    --action "$action" \
    --principal "*" \
    --function-url-auth-type NONE >/dev/null
}

ensure_function_url_permission FunctionURLAllowPublicAccess lambda:InvokeFunctionUrl
ensure_function_url_permission FunctionURLAllowPublicInvoke lambda:InvokeFunction

FUNCTION_URL="$(aws lambda get-function-url-config --function-name "$LAMBDA_NAME" --query FunctionUrl --output text)"
FUNCTION_URL="${FUNCTION_URL%/}"

########################################
# 6. OIDC de GitHub + roles efímeros
########################################
echo "==> [7/8] OIDC de GitHub Actions y roles de despliegue/ingesta"
OIDC_ARN="arn:aws:iam::${ACCOUNT_ID}:oidc-provider/token.actions.githubusercontent.com"
if ! aws iam get-open-id-connect-provider --open-id-connect-provider-arn "$OIDC_ARN" >/dev/null 2>&1; then
  aws iam create-open-id-connect-provider \
    --url https://token.actions.githubusercontent.com \
    --client-id-list sts.amazonaws.com \
    --thumbprint-list 6938fd4d98bab03faadb97b34396831e3780aea1 >/dev/null
  echo "    Proveedor OIDC creado."
else
  echo "    El proveedor OIDC ya existe."
fi

render "$ROOT_DIR/infra/iam/github-deploy-trust-policy.json" "$TMP_DIR/deploy-trust.json" \
  "ACCOUNT_ID=$ACCOUNT_ID" "GITHUB_REPO=$GITHUB_REPO_FULL" "GITHUB_BRANCH=$GITHUB_BRANCH"
render "$ROOT_DIR/infra/iam/github-deploy-policy.json" "$TMP_DIR/deploy-policy.json" \
  "FUNCTION_ARN=$FUNCTION_ARN"
render "$ROOT_DIR/infra/iam/github-ingest-trust-policy.json" "$TMP_DIR/ingest-trust.json" \
  "ACCOUNT_ID=$ACCOUNT_ID" "GITHUB_REPO=$GITHUB_REPO_FULL" "GITHUB_BRANCH=$GITHUB_BRANCH"
render "$ROOT_DIR/infra/iam/github-ingest-policy.json" "$TMP_DIR/ingest-policy.json" \
  "BUCKET=$BUCKET"

ensure_role() {
  local role_name="$1" trust_file="$2" description="$3"
  if aws iam get-role --role-name "$role_name" >/dev/null 2>&1; then
    aws iam update-assume-role-policy \
      --role-name "$role_name" \
      --policy-document "file://$trust_file" >/dev/null
  else
    aws iam create-role \
      --role-name "$role_name" \
      --assume-role-policy-document "file://$trust_file" \
      --description "$description" >/dev/null
    aws iam wait role-exists --role-name "$role_name"
  fi
}

ensure_role "$GITHUB_DEPLOY_ROLE_NAME" "$TMP_DIR/deploy-trust.json" "Deploy de la Lambda desde GitHub Actions"
aws iam put-role-policy \
  --role-name "$GITHUB_DEPLOY_ROLE_NAME" \
  --policy-name "meteo-pipeline-deploy" \
  --policy-document "file://$TMP_DIR/deploy-policy.json"

ensure_role "$GITHUB_INGEST_ROLE_NAME" "$TMP_DIR/ingest-trust.json" "Ingesta diaria desde GitHub Actions"
aws iam put-role-policy \
  --role-name "$GITHUB_INGEST_ROLE_NAME" \
  --policy-name "meteo-pipeline-ingest" \
  --policy-document "file://$TMP_DIR/ingest-policy.json"

########################################
# 7. Salidas
########################################
echo "==> [8/8] Guardando salidas en scripts/aws.outputs.env"
cat > "$ROOT_DIR/scripts/aws.outputs.env" <<EOF
AWS_REGION=$AWS_REGION
ACCOUNT_ID=$ACCOUNT_ID
BUCKET=$BUCKET
LAMBDA_NAME=$LAMBDA_NAME
LAMBDA_ROLE_ARN=$LAMBDA_ROLE_ARN
FUNCTION_URL=$FUNCTION_URL
SSM_PARAM=$SSM_PARAM
SNAPSHOT_PREFIX=$SNAPSHOT_PREFIX
GITHUB_DEPLOY_ROLE_ARN=$GITHUB_DEPLOY_ROLE_ARN
GITHUB_INGEST_ROLE_ARN=$GITHUB_INGEST_ROLE_ARN
BUDGET_NAME=$BUDGET_NAME
EOF

if [[ "$SETUP_GITHUB" == "1" ]]; then
  echo "==> Configurando GitHub (gh)"
  "$ROOT_DIR/scripts/github_setup.sh"
fi

cat <<EOF

============================================================
 Infraestructura lista
============================================================
 API Function URL : $FUNCTION_URL
 Bucket           : s3://$BUCKET/$SNAPSHOT_PREFIX
 Rol deploy       : $GITHUB_DEPLOY_ROLE_ARN
 Rol ingest       : $GITHUB_INGEST_ROLE_ARN
 Salidas          : scripts/aws.outputs.env

 Siguiente paso:
   1. Publica el repositorio en GitHub.
   2. Ejecuta ./scripts/github_setup.sh (o SETUP_GITHUB=1 en aws.env).
   3. En GitHub: Settings > Environments > production > Required reviewers.
   4. Lanza el workflow "ingest" (workflow_dispatch) para crear el primer snapshot.
   5. Comprueba:
        curl "$FUNCTION_URL/health"
        curl "$FUNCTION_URL/municipios"

 Verificación de seguridad:
   aws s3api get-bucket-policy-status --bucket $BUCKET
   aws iam get-role-policy --role-name $LAMBDA_ROLE_NAME --policy-name meteo-pipeline-lambda
   aws iam get-role-policy --role-name $GITHUB_DEPLOY_ROLE_NAME --policy-name meteo-pipeline-deploy

 Destruir todo: ./scripts/aws_teardown.sh
============================================================
EOF

if [[ "$EMULATOR" == "1" ]]; then
  cat <<'EOF'

 Modo AWS Emulator: se ha desplegado el handler mínimo (handler.handler).
 El ZIP de producción (FastAPI + Mangum) se usa solo contra AWS real.
 Guía: docs/emulator.md
EOF
fi
