# Probar el despliegue en AWS Emulator

[AWS Emulator](https://docs.aws.amazon.com/emulator/latest/userguide/what-is-service.html)
es un emulador local de las APIs de AWS. Este proyecto está desplegado y
verificado contra el emulador en `https://127.0.0.1:9297`, sin cuenta de AWS.

> **No sustituye a la prueba en AWS real.** El emulador no valida cuotas,
> facturación ni el runtime real de Lambda. Sirve para ensayar el
> aprovisionamiento, IAM, S3, SSM y el contrato HTTP antes de tocar AWS.

## 1. Limitación del runtime de Lambda

El runtime Python del emulador usa **RustPython** y no puede cargar
`pydantic-core` (una extensión nativa de CPython). Por eso el ZIP de producción
(`src.api.lambda_handler.handler` con FastAPI + Mangum) falla al importar en el
emulador:

```
Runtime.ImportModuleError: cannot import name 'TaskGroup' from 'anyio.abc'
```

Para poder ejecutar la API de extremo a extremo se incluye un handler mínimo
solo para el emulador:

- `scripts/emulator/handler.py`: sirve el mismo contrato JSON y lee el snapshot
  de S3 con `boto3` (que el emulador sí proporciona al guest).
- `scripts/build_lambda_emulator.sh`: genera `build/lambda-emulator.zip` (~9 KB,
  con el panel incluido).

En AWS real **no se usa**: `scripts/build_lambda.sh` y
`src/api/lambda_handler.py` siguen siendo el camino de producción.

## 2. Apuntar la CLI al emulador

El emulador escribe sus credenciales efímeras y su CA en
`~/.aws/emulator/9297/`. En la shell donde vayas a desplegar:

```bash
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_PROFILE

export AWS_ENDPOINT_URL=https://127.0.0.1:9297
export AWS_SHARED_CREDENTIALS_FILE="$HOME/.aws/emulator/9297/emulator_credentials"
export AWS_CONFIG_FILE="$HOME/.aws/emulator/9297/config"
export AWS_CA_BUNDLE="$HOME/.aws/emulator/9297/ca.pem"
export AWS_EC2_METADATA_DISABLED=true
export AWS_DISABLE_HOST_PREFIX_INJECTION=true
export AWS_REGION=us-east-1
export AWS_DEFAULT_REGION=us-east-1

aws sts get-caller-identity
# Account: 000000000000, Arn: ...:user/emulator
```

## 3. Aprovisionar

En `scripts/aws.env` (copia de `scripts/aws.env.example`):

```bash
AWS_REGION=us-east-1
EMULATOR=1
BUDGET_EMAIL=demo@example.com
GITHUB_OWNER=tu-usuario
GITHUB_REPO=meteo-pipeline
```

`EMULATOR=1` hace que `aws_setup.sh` empaquete y despliegue el handler mínimo
en lugar del ZIP de FastAPI.

```bash
./scripts/aws_setup.sh
```

Crea lo mismo que contra AWS: presupuesto, bucket privado/versionado, log
group, rol IAM, Lambda + Function URL, proveedor OIDC y roles de GitHub. La
URL anunciada tiene esta forma local:

```
https://127.0.0.1:32949/_aws/lambda-url/<id>
```

## 4. Crear el primer snapshot

La ingesta sube a S3 usando el mismo endpoint del emulador:

```bash
export AWS_ENDPOINT_URL=https://127.0.0.1:9297
export AWS_CA_BUNDLE="$HOME/.aws/emulator/9297/ca.pem"
export AWS_SHARED_CREDENTIALS_FILE="$HOME/.aws/emulator/9297/emulator_credentials"
export AWS_CONFIG_FILE="$HOME/.aws/emulator/9297/config"
export AWS_EC2_METADATA_DISABLED=true
export AWS_DISABLE_HOST_PREFIX_INJECTION=true

source scripts/aws.outputs.env
export DATABASE_URL=postgresql://meteo:meteo@localhost:5432/meteo
export DATA_SOURCE=open-meteo
export SNAPSHOT_BUCKET="$BUCKET"
export SNAPSHOT_PREFIX="$SNAPSHOT_PREFIX"

make up
make ingest
aws s3 ls "s3://$SNAPSHOT_BUCKET/snapshots/"
```

La segunda ejecución del mismo día crea una **versión nueva** del objeto; se
comprueba con:

```bash
aws s3api list-object-versions --bucket "$BUCKET" --prefix snapshots/ \
  --query 'Versions[].[Key,VersionId,IsLatest]' --output text
```

## 5. Probar la API

```bash
source scripts/aws.outputs.env

# Panel visual: ábrelo en el navegador y acepta el certificado del emulador
echo "${FUNCTION_URL}/"

curl --cacert "$AWS_CA_BUNDLE" "$FUNCTION_URL/health"
curl --cacert "$AWS_CA_BUNDLE" "$FUNCTION_URL/municipios"
curl --cacert "$AWS_CA_BUNDLE" "$FUNCTION_URL/prediccion/28079"
curl --cacert "$AWS_CA_BUNDLE" -i "$FUNCTION_URL/prediccion/99999"   # 404
```

El panel (`/`) incluye buscador por nombre/provincia/código INE y permite
añadir o quitar municipios de la vista. El estado se guarda en `localStorage`.

Resultado esperado:

```json
{"status": "ok", "snapshot": {"loaded": true, "generated_at": "...", "source": "open-meteo"}, "aemet_key": false}
```

`aemet_key` pasa a `true` si existe el parámetro SSM:

```bash
aws ssm put-parameter --name "$SSM_PARAM" --type SecureString \
  --value "clave-demo" --overwrite
curl --cacert "$AWS_CA_BUNDLE" "$FUNCTION_URL/health"
aws ssm delete-parameter --name "$SSM_PARAM"
```

## 6. Verificar la configuración

```bash
aws s3api get-bucket-policy-status --bucket "$BUCKET"      # IsPublic: false
aws s3api get-bucket-versioning --bucket "$BUCKET"          # Enabled
aws s3api get-bucket-encryption --bucket "$BUCKET"          # AES256
aws logs describe-log-groups \
  --query "logGroups[?logGroupName=='/aws/lambda/$LAMBDA_NAME'].retentionInDays"
aws budgets describe-budget --account-id 000000000000 \
  --budget-name meteo-pipeline-monthly --query 'Budget.BudgetLimit'
aws iam get-role-policy --role-name meteo-pipeline-lambda \
  --policy-name meteo-pipeline-lambda
```

## 7. Destruir

```bash
./scripts/aws_teardown.sh --yes
```

## Diferencias con AWS real

| Pieza | AWS real | Emulador |
|---|---|---|
| Runtime | CPython 3.12 | RustPython |
| Handler | `src.api.lambda_handler.handler` (FastAPI + Mangum) | `handler.handler` (mínimo) |
| URL | `https://<id>.lambda-url.<region>.on.aws/` | `https://127.0.0.1:<puerto>/_aws/lambda-url/<id>/` |
| Certificado | TLS público | CA propia en `~/.aws/emulator/9297/ca.pem` |
| Cuenta | la tuya | `000000000000` |
| Coste | capa gratuita | 0 |

La lógica de datos (ingesta, PostgreSQL, snapshot, contrato JSON) es idéntica.
El handler mínimo **sí sirve el panel visual** (`/`), pero no Swagger (`/docs`)
ni `/openapi.json`; para eso está la app FastAPI en local (`make api`) y en AWS
real.
