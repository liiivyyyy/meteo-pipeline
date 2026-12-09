# Desplegar `meteo-pipeline` en AWS

Esta guía explica **qué se crea, por qué y cómo verificarlo**. El camino corto
es `scripts/aws_setup.sh`; el camino manual está debajo para entender cada
pieza (y para la entrevista).

> **Coste objetivo: 0 €.** Solo se usan servicios con capa gratuita permanente
> o consumo mínimo: S3, Lambda, CloudWatch Logs, SSM Parameter Store y Budgets.
> No hay EC2, RDS, NAT Gateway ni API Gateway.
>
> ¿Aún no tienes cuenta de AWS? Todo el aprovisionamiento se puede ensayar en
> **AWS Emulator** sin credenciales reales: ver [`docs/emulator.md`](emulator.md).
> La Lambda del emulador usa un handler mínimo porque su runtime (RustPython) no
> carga `pydantic-core`; en AWS real se despliega el handler de FastAPI.

---

## 0. Requisitos previos

1. Cuenta de AWS. Si es nueva, revisa el plan vigente (desde julio de 2025 las
   cuentas nuevas tienen un plan de 6 meses con créditos, no los 12 meses
   clásicos).
2. **No uses el usuario root.** Crea un usuario IAM de laboratorio con MFA y
   `AdministratorAccess` solo para aprovisionar. Los roles que usa el proyecto
   en ejecución sí son de mínimo privilegio.
3. AWS CLI v2:

   ```bash
   aws --version
   aws configure
   # AWS Access Key ID / Secret / region (eu-west-1) / output json
   aws sts get-caller-identity
   ```

4. Docker (para PostgreSQL en local/CI).
5. Un correo para las alarmas de presupuesto.

---

## 1. Presupuesto ANTES de crear recursos

Esto es lo primero, no lo último.

### Consola

`Billing and Cost Management` → `Budgets` → `Create budget` → `Monthly cost
budget` → 1 USD → alerta al 80 % → tu correo.

### CLI (lo que hace el script)

```bash
aws budgets create-budget \
  --account-id "$(aws sts get-caller-identity --query Account --output text)" \
  --budget '{
    "BudgetName":"meteo-pipeline-monthly",
    "BudgetLimit":{"Amount":"1","Unit":"USD"},
    "TimeUnit":"MONTHLY",
    "BudgetType":"COST"
  }' \
  --notifications-with-subscribers '[{
    "Notification":{"NotificationType":"ACTUAL","ComparisonOperator":"GREATER_THAN","Threshold":80,"ThresholdType":"PERCENTAGE"},
    "Subscribers":[{"SubscriptionType":"EMAIL","Address":"tu@correo"}]
  }]'
```

Confirma el correo que envía AWS Budgets o las alarmas no llegarán.

---

## 2. Camino rápido: `scripts/aws_setup.sh`

```bash
cp scripts/aws.env.example scripts/aws.env
# Edita: BUDGET_EMAIL, GITHUB_OWNER, GITHUB_REPO y, si tienes, AEMET_API_KEY
./scripts/aws_setup.sh
```

Crea, en este orden:

1. Presupuesto de 1 USD con alarma al 80 %.
2. Bucket S3 privado, versionado, cifrado SSE-S3 y política TLS-only.
3. Parámetro SSM `SecureString` con la clave de AEMET (si la hay).
4. Log group de CloudWatch con retención de 7 días.
5. Rol IAM de la Lambda (solo `GetObject`/`ListBucket` del prefijo
   `snapshots/`, `ssm:GetParameter` de ese parámetro y sus logs).
6. Lambda Python 3.12, 256 MB, 10 s, con Function URL pública de solo lectura.
7. Proveedor OIDC de GitHub y dos roles efímeros: deploy e ingesta.
8. `scripts/aws.outputs.env` con los ARN, el bucket y la URL.

Al terminar imprime la URL y los comandos de verificación.

### Qué NO hace

- No crea recursos fuera de la lista anterior.
- No guarda secretos en el repositorio.
- No configura el revisor del entorno `production` en GitHub (eso es manual).

---

## 3. Paso a paso manual

```bash
ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"
BUCKET="meteo-pipeline-$ACCOUNT_ID"
REGION="eu-west-1"
SSM_PARAM="/meteo-pipeline/aemet-api-key"
LAMBDA_NAME="meteo-pipeline-api"
GITHUB_REPO_FULL="tu-usuario/meteo-pipeline"
```

### 3.1 Bucket S3

```bash
aws s3api create-bucket \
  --bucket "$BUCKET" \
  --create-bucket-configuration LocationConstraint="$REGION"

# Bloquea todo acceso público (esto es lo que verifica el criterio de aceptación)
aws s3api put-public-access-block \
  --bucket "$BUCKET" \
  --public-access-block-configuration \
  "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"

# Versionado: cada snapshot diario conserva su versión
aws s3api put-bucket-versioning \
  --bucket "$BUCKET" --versioning-configuration Status=Enabled

# Cifrado en reposo SSE-S3
aws s3api put-bucket-encryption \
  --bucket "$BUCKET" \
  --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"},"BucketKeyEnabled":false}]}'

# Política: deniega HTTP sin TLS (sustituye el placeholder del bucket)
sed "s|__BUCKET__|$BUCKET|g" infra/iam/s3-bucket-policy.json > /tmp/s3-policy.json
aws s3api put-bucket-policy --bucket "$BUCKET" --policy file:///tmp/s3-policy.json
```

**Por qué:** el snapshot no es público; la Lambda lo lee con su rol. El
versionado permite recuperar el snapshot de ayer si una ingesta sale mal.

Verificación:

```bash
aws s3api get-bucket-policy-status --bucket "$BUCKET"
# {"PolicyStatus":{"IsPublic":false}}
aws s3api get-bucket-versioning --bucket "$BUCKET"
# {"Status":"Enabled"}
```

### 3.2 Clave de AEMET en SSM

```bash
aws ssm put-parameter \
  --name "/meteo-pipeline/aemet-api-key" \
  --type SecureString \
  --value "TU_CLAVE" \
  --overwrite
```

La Lambda recibe el **nombre** del parámetro (`AEMET_PARAM_NAME`), nunca el
valor. En `/health` solo se publica un booleano (`aemet_key: true/false`).

Si no tienes clave, deja el parámetro sin crear: la ingesta usará Open-Meteo y
la API funcionará igual.

### 3.3 Rol de la Lambda

```bash
# 1) Confianza: solo lambda.amazonaws.com
aws iam create-role \
  --role-name meteo-pipeline-lambda \
  --assume-role-policy-document file://infra/iam/lambda-trust-policy.json

# 2) Permisos: renderiza los ARN reales en la plantilla
SSM_PARAM_ARN="arn:aws:ssm:$REGION:$ACCOUNT_ID:parameter${SSM_PARAM}"
LOG_GROUP_STREAM_ARN="arn:aws:logs:$REGION:$ACCOUNT_ID:log-group:/aws/lambda/$LAMBDA_NAME:*"
sed -e "s|__BUCKET__|$BUCKET|g" \
    -e "s|__SSM_PARAM_ARN__|$SSM_PARAM_ARN|g" \
    -e "s|__LOG_GROUP_STREAM_ARN__|$LOG_GROUP_STREAM_ARN|g" \
    infra/iam/lambda-policy.json > /tmp/lambda-policy.json

aws iam put-role-policy \
  --role-name meteo-pipeline-lambda \
  --policy-name meteo-pipeline-lambda \
  --policy-document file:///tmp/lambda-policy.json
```

La política resultante **no tiene `"Resource": "*"` ni acciones comodín**. Los
únicos `*` son el sufijo del prefijo `snapshots/` y del log stream, que AWS
exige para leer objetos y escribir logs; están acotados a **este** bucket y a
**este** log group:

- `s3:GetObject` en `arn:aws:s3:::BUCKET/snapshots/*`
- `s3:ListBucket` en el bucket, condicionado a `s3:prefix = snapshots/`
- `ssm:GetParameter` en el ARN exacto del parámetro
- `logs:CreateLogStream` y `logs:PutLogEvents` en su log group

Verificación:

```bash
aws iam get-role-policy \
  --role-name meteo-pipeline-lambda \
  --policy-name meteo-pipeline-lambda
```

### 3.4 CloudWatch

```bash
aws logs create-log-group --log-group-name /aws/lambda/meteo-pipeline-api
aws logs put-retention-policy \
  --log-group-name /aws/lambda/meteo-pipeline-api \
  --retention-in-days 7
```

Sin retención, los logs se guardan para siempre y el coste crece en silencio.

### 3.5 Lambda + Function URL

```bash
./scripts/build_lambda.sh   # genera build/lambda.zip (CPython 3.12, x86_64)

aws lambda create-function \
  --function-name meteo-pipeline-api \
  --runtime python3.12 \
  --handler src.api.lambda_handler.handler \
  --role "arn:aws:iam::$ACCOUNT_ID:role/meteo-pipeline-lambda" \
  --zip-file fileb://build/lambda.zip \
  --timeout 10 \
  --memory-size 256 \
  --environment "Variables={SNAPSHOT_BUCKET=$BUCKET,SNAPSHOT_PREFIX=snapshots/,AEMET_PARAM_NAME=/meteo-pipeline/aemet-api-key}"

aws lambda wait function-active --function-name meteo-pipeline-api

aws lambda create-function-url-config \
  --function-name meteo-pipeline-api \
  --auth-type NONE

aws lambda add-permission \
  --function-name meteo-pipeline-api \
  --statement-id FunctionURLAllowPublicAccess \
  --action lambda:InvokeFunctionUrl \
  --principal "*" \
  --function-url-auth-type NONE

# El segundo permiso es el de la invocación que hay DETRÁS de la URL. La
# condición lo limita a peticiones que llegan por la Function URL, así que no
# permite invocar la función directamente por API.
aws lambda add-permission \
  --function-name meteo-pipeline-api \
  --statement-id FunctionURLAllowPublicInvoke \
  --action lambda:InvokeFunction \
  --principal "*" \
  --function-url-auth-type NONE
```

La URL sale con:

```bash
aws lambda get-function-url-config \
  --function-name meteo-pipeline-api \
  --query FunctionUrl --output text
```

**Decisión:** `AuthType=NONE` porque la API es de solo lectura y los datos son
públicos. Está razonado en `adr/005-function-url-publica.md`.

### 3.6 OIDC de GitHub: dos roles, cero claves

```bash
# Proveedor (una vez por cuenta)
aws iam create-open-id-connect-provider \
  --url https://token.actions.githubusercontent.com \
  --client-id-list sts.amazonaws.com \
  --thumbprint-list 6938fd4d98bab03faadb97b34396831e3780aea1
```

Sustituye `__ACCOUNT_ID__`, `__GITHUB_REPO__` (owner/repo) y
`__GITHUB_BRANCH__` en:

- `infra/iam/github-deploy-trust-policy.json`
- `infra/iam/github-deploy-policy.json` (`__FUNCTION_ARN__`)
- `infra/iam/github-ingest-trust-policy.json`
- `infra/iam/github-ingest-policy.json` (`__BUCKET__`)

El camino rápido es dejar que `aws_setup.sh` los renderice. Si lo haces a mano:

```bash
FUNCTION_ARN="arn:aws:lambda:$REGION:$ACCOUNT_ID:function:$LAMBDA_NAME"

sed -e "s|__ACCOUNT_ID__|$ACCOUNT_ID|g" \
    -e "s|__GITHUB_REPO__|$GITHUB_REPO_FULL|g" \
    -e "s|__GITHUB_BRANCH__|main|g" \
    infra/iam/github-deploy-trust-policy.json > /tmp/deploy-trust.json
sed -e "s|__FUNCTION_ARN__|$FUNCTION_ARN|g" \
    infra/iam/github-deploy-policy.json > /tmp/deploy-policy.json
sed -e "s|__ACCOUNT_ID__|$ACCOUNT_ID|g" \
    -e "s|__GITHUB_REPO__|$GITHUB_REPO_FULL|g" \
    -e "s|__GITHUB_BRANCH__|main|g" \
    infra/iam/github-ingest-trust-policy.json > /tmp/ingest-trust.json
sed -e "s|__BUCKET__|$BUCKET|g" \
    infra/iam/github-ingest-policy.json > /tmp/ingest-policy.json

aws iam create-role \
  --role-name meteo-pipeline-github-deploy \
  --assume-role-policy-document file:///tmp/deploy-trust.json
aws iam put-role-policy \
  --role-name meteo-pipeline-github-deploy \
  --policy-name meteo-pipeline-deploy \
  --policy-document file:///tmp/deploy-policy.json

aws iam create-role \
  --role-name meteo-pipeline-github-ingest \
  --assume-role-policy-document file:///tmp/ingest-trust.json
aws iam put-role-policy \
  --role-name meteo-pipeline-github-ingest \
  --policy-name meteo-pipeline-ingest \
  --policy-document file:///tmp/ingest-policy.json
```

**El detalle que suele romperse:** el `sub` del token. Si el job de deploy usa
`environment: production`, el `sub` es
`repo:owner/repo:environment:production`, no
`repo:owner/repo:ref:refs/heads/main`. La política de confianza del deploy
acepta ambos. El rol de ingesta solo acepta `main`, porque el workflow
programado no usa entorno.

### 3.7 Configurar GitHub

Con `gh` autenticado:

```bash
./scripts/github_setup.sh
```

O a mano en `Settings → Secrets and variables → Actions`:

| Tipo | Nombre | Valor |
|---|---|---|
| Secret | `AWS_DEPLOY_ROLE_ARN` | ARN del rol `meteo-pipeline-github-deploy` |
| Secret | `AWS_INGEST_ROLE_ARN` | ARN del rol `meteo-pipeline-github-ingest` |
| Secret | `AEMET_API_KEY` | opcional; si falta se usa Open-Meteo |
| Variable | `AWS_REGION` | `eu-west-1` |
| Variable | `LAMBDA_NAME` | `meteo-pipeline-api` |
| Variable | `SNAPSHOT_BUCKET` | `meteo-pipeline-<account-id>` |
| Variable | `SNAPSHOT_PREFIX` | `snapshots/` |
| Variable | `AEMET_PARAM_NAME` | `/meteo-pipeline/aemet-api-key` |

Y en `Settings → Environments → production → Required reviewers`, añádete a ti
mismo. Sin eso, el job de deploy no se detiene a esperar aprobación.

Para que **CI bloquee el merge**, crea una regla de protección de `main` en
`Settings → Branches` y marca el check `ruff + gitleaks + pytest` como
obligatorio. El workflow solo publica el resultado; la regla es lo que impide
fusionar en rojo.

---

## 4. Primera ejecución y verificación

```bash
# Carga BUCKET, FUNCTION_URL y LAMBDA_NAME generados por aws_setup.sh
source scripts/aws.outputs.env

# 1. Lanza la ingesta (o espera al cron de las 06:00 UTC)
gh workflow run ingest.yml

# 2. Comprueba el snapshot
aws s3 ls "s3://$BUCKET/snapshots/"

# 3. Comprueba la API
curl "$FUNCTION_URL/health"
curl "$FUNCTION_URL/municipios"
curl "$FUNCTION_URL/prediccion/28079"

# 4. Logs de la invocación
aws logs tail /aws/lambda/meteo-pipeline-api --since 10m
```

Si `/health` devuelve `snapshot.loaded: false`, aún no hay snapshot o el rol no
puede leerlo. Si devuelve `status: degraded`, revisa el log de la Lambda.

### Checklist de seguridad

```bash
# Bucket privado
aws s3api get-bucket-policy-status --bucket "$BUCKET"
# -> "IsPublic": false

# Ningún "*" en la política de la Lambda (revisión visual)
aws iam get-role-policy \
  --role-name meteo-pipeline-lambda \
  --policy-name meteo-pipeline-lambda \
  --query 'PolicyDocument.Statement[].[Action,Resource]' --output text

# El rol de deploy solo toca esa función
aws iam get-role-policy \
  --role-name meteo-pipeline-github-deploy \
  --policy-name meteo-pipeline-deploy
```

---

## 5. Coste real esperado

| Servicio | Uso | Coste |
|---|---|---|
| Lambda | 1 ejecución/día de demo + peticiones sueltas; 256 MB, <1 s | 0 € (capa gratuita: 1 M peticiones y 400 000 GB-s/mes) |
| S3 | 1 objeto/día de ~20 KB + versiones | 0 € (5 GB gratuitos) |
| CloudWatch Logs | retención 7 días | 0 € (5 GB gratuitos) |
| SSM Parameter Store | 1 SecureString estándar | 0 € |
| Budgets | 1 presupuesto | 0 € (los dos primeros son gratis) |
| GitHub Actions | repo público | 0 € |

**Lo que sí costaría dinero:** dejar la Function URL recibiendo tráfico masivo,
subir objetos grandes, o activar RDS/EC2. El presupuesto y el teardown existen
para eso.

---

## 6. Destruir todo

```bash
./scripts/aws_teardown.sh          # pide confirmación
./scripts/aws_teardown.sh --yes    # sin preguntar
```

Borra Lambda, Function URL, log group, bucket (incluidas **todas** las
versiones y delete markers), parámetro SSM, roles IAM, presupuesto y proveedor
OIDC. Después revisa Cost Explorer a las 24 h.

Si compartes el proveedor OIDC con otros proyectos:

```bash
DELETE_OIDC_PROVIDER=0 ./scripts/aws_teardown.sh
```

---

## 7. Problemas típicos

| Síntoma | Causa probable | Solución |
|---|---|---|
| `Not authorized to perform sts:AssumeRoleWithWebIdentity` | `sub` del token no coincide con la política de confianza | Revisa owner/repo, rama y si el job usa `environment: production` |
| `AccessDenied` al subir a S3 en el workflow de ingesta | Prefijo o bucket distintos, o rol sin `s3:PutObject` | Comprueba `SNAPSHOT_BUCKET`, `SNAPSHOT_PREFIX` y la política del rol |
| Function URL devuelve 403 | Falta `add-permission` o `AuthType` no es `NONE` | Repite `aws lambda add-permission ...` |
| Lambda devuelve 500 | Error de importación (ZIP con ruedas de otra arquitectura) o variable mal | `aws logs tail`, reconstruye con `build_lambda.sh` (fuerza x86_64/cp312) |
| `/municipios` devuelve 503 | No hay snapshot en S3 o el rol no lista/lee | Lanza la ingesta y revisa la política del rol |
| AEMET devuelve 429 | Límite de peticiones (~50/min) | La ingesta ya espacia 0,6 s; reduce municipios o usa Open-Meteo |
| El cron no se ejecuta | GitHub desactiva los workflows programados tras 60 días sin actividad | Haz un commit o usa `workflow_dispatch` |
| `aws budgets` da `AccessDenied` | El usuario no tiene permisos de Budgets | Usa un usuario admin solo para el setup |

---

## 8. Mapa script ↔ pasos manuales

| Paso manual | Lo hace `aws_setup.sh` |
|---|---|
| Presupuesto | Sí |
| Bucket + BPA + versionado + cifrado + política | Sí |
| SSM SecureString | Sí (si hay clave) |
| Log group + retención | Sí |
| Rol Lambda + política | Sí |
| Empaquetar y crear/actualizar Lambda | Sí |
| Function URL + permiso público | Sí |
| Proveedor OIDC + roles deploy/ingest | Sí |
| Secretos y variables de GitHub | Opcional (`SETUP_GITHUB=1`) |
| Revisor del entorno `production` | **No** (manual) |
| Teardown | `scripts/aws_teardown.sh` |
