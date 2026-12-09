# meteo-pipeline

[![ci](https://github.com/OWNER/REPO/actions/workflows/ci.yml/badge.svg)](https://github.com/OWNER/REPO/actions/workflows/ci.yml)

Pipeline diario que consume una API meteorológica, valida los datos, los
guarda en PostgreSQL con un *upsert* idempotente, publica un snapshot en S3 y
sirve una API de solo lectura (JSON) más un panel visual HTML desde AWS Lambda.
Todo se despliega con GitHub Actions usando OIDC (sin claves de AWS de larga
duración).

> Sustituye `OWNER/REPO` por tu usuario y repositorio para que el badge
> funcione. El proyecto está pensado para ser público desde el primer commit.

---

## Estado

| Bloque | Estado |
|---|---|
| Ingesta local (AEMET + Open-Meteo) | ✅ probada |
| PostgreSQL: esquema, upsert, vista, informe | ✅ probado |
| API FastAPI + snapshot | ✅ probada |
| Panel visual HTML (`/`) | ✅ con buscador y vista personalizable |
| Tests y lint | ✅ 26 tests, `ruff` limpio |
| Workflows CI/CD | ✅ escritos |
| Despliegue en AWS Emulator | ✅ probado (S3, IAM, SSM, Lambda, Function URL) |
| Infraestructura AWS real | 🟡 script listo, **pendiente de ejecutar en tu cuenta** |
| Demo grabada | ⬜ pendiente |

La parte AWS no se puede dar por hecha hasta ejecutar
[`docs/aws-setup.md`](docs/aws-setup.md) y ver la Function URL respondiendo.

---

## Qué demuestra

- **Scripting:** Python 3.12 con cliente HTTP, reintentos con backoff,
  validación con Pydantic y CLI.
- **SQL:** esquema con FK/CHECK/UNIQUE, `INSERT ... ON CONFLICT`, índice
  justificado con `EXPLAIN ANALYZE`, vista con función de ventana y consulta
  con `JOIN` + agregación.
- **APIs:** consumo de AEMET OpenData (cabecera `api_key`) y API propia con
  FastAPI, contrato OpenAPI y 404 documentado.
- **AWS:** S3 privado y versionado, Lambda con Function URL, IAM de mínimo
  privilegio, CloudWatch con retención, SSM `SecureString` y Budgets.
- **CI/CD:** tres workflows con permisos mínimos, OIDC, gitleaks y tests que
  bloquean el merge.
- **Secretos:** ni una clave en el código ni en el historial.

---

## Arquitectura

```
                    ┌──────────────────────────────────────┐
   GitHub Actions   │  ingest.yml  (cron 06:00 UTC)        │
   ───────────────  │  1. ruff / pytest                    │
                    │  2. docker compose up postgres:16    │
                    │  3. python -m src.ingest             │
                    └───────────────┬──────────────────────┘
                                    │
              ┌─────────────────────┼──────────────────────┐
              ▼                     ▼                      ▼
      ┌──────────────┐     ┌───────────────┐      ┌────────────────┐
      │ AEMET /      │     │ PostgreSQL 16 │      │ S3 (privado,   │
      │ Open-Meteo   │     │ (contenedor)  │      │ versionado)    │
      └──────────────┘     └───────────────┘      │ snapshots/*.json│
                                                  └───────┬────────┘
                                                          │
                    ┌─────────────────────────────────────▼──────────┐
                    │  Lambda Python 3.12 + Function URL             │
                    │  GET /municipios                               │
                    │  GET /prediccion/{municipio_id}                │
                    │  GET /health                                   │
                    └─────────────────────▲──────────────────────────┘
                                          │ deploy.yml (OIDC + aprobación)
                                    GitHub Actions
```

**Por qué PostgreSQL en el runner y no en RDS:** coste 0 y reproducibilidad.
La Lambda no toca la base de datos: lee el snapshot de S3. Está razonado en
[`adr/001-postgres-en-runner.md`](adr/001-postgres-en-runner.md) y
[`adr/003-snapshot-en-s3.md`](adr/003-snapshot-en-s3.md).

---

## Inicio rápido (local)

Requisitos: Python 3.12+, Docker con Compose y `make`.

```bash
git clone https://github.com/OWNER/REPO.git meteo-pipeline
cd meteo-pipeline

make setup     # crea .venv e instala dependencias
make up        # postgres:16 + migraciones
make ingest    # descarga, valida y hace upsert + snapshot + informe
make api       # http://127.0.0.1:8000/docs
```

`make ingest` usa **Open-Meteo** si no hay clave de AEMET. Para usar AEMET:

```bash
export AEMET_API_KEY="tu-clave"    # nunca la commitees
make ingest
```

Variables disponibles en [`.env.example`](.env.example). El código no carga
`.env` automáticamente: exporta las variables o pásalas en el comando.

### Tests

```bash
make up
make test      # unitarios + integración contra Postgres
make lint
```

Sin `DATABASE_URL`, los tests de integración se saltan; el resto corre igual.

---

## API

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/` | Panel visual HTML: buscador y vista de municipios |
| `GET` | `/municipios` | Municipios cargados en el último snapshot |
| `GET` | `/prediccion/{municipio_id}` | Próximos 7 días. `404` si no existe |
| `GET` | `/buscar?q=...` | Busca municipios de España (AEMET si hay clave; si no, Open-Meteo) |
| `GET` | `/prediccion-externa` | Predicción en vivo por coordenadas (Open-Meteo) |
| `GET` | `/health` | Estado del snapshot y de la configuración |
| `GET` | `/docs` | Swagger UI (enlaza al panel visual) |
| `GET` | `/openapi.json` | Contrato OpenAPI (también en [`openapi.json`](openapi.json)) |

Abre `http://127.0.0.1:8000/` en el navegador para el panel: busca por nombre,
provincia o código INE, y añade o quita municipios de la vista. Si el municipio
no está en el snapshot, el buscador lo encuentra vía Open-Meteo y la tarjeta se
carga **en vivo** (marcada “en vivo”, no viene del S3 diario). La selección se
guarda en `localStorage`; el tema claro/oscuro también.

```bash
curl http://127.0.0.1:8000/municipios
curl http://127.0.0.1:8000/prediccion/28079

# En AWS
curl "$FUNCTION_URL/municipios"
curl "$FUNCTION_URL/prediccion/28079"
```

Ejemplo de respuesta:

```json
{
  "generado_en": "2026-12-06T06:03:11Z",
  "fuente": "aemet",
  "municipio": { "id": "28079", "nombre": "Madrid", "provincia": "Madrid" },
  "dias": [
    {
      "fecha": "2026-12-06",
      "temp_max": 12.0,
      "temp_min": 4.1,
      "prob_precipitacion": 40,
      "humedad_media": 55,
      "viento_kmh": 15.0,
      "descripcion": "Nuboso"
    }
  ]
}
```

Municipios cubiertos: Madrid (`28079`), Barcelona (`08019`), Valencia
(`46250`), Sevilla (`41091`) y Zaragoza (`50297`).

---

## Snapshot

Cada ejecución escribe `snapshots/YYYY-MM-DD.json` y lo sube al prefijo
`s3://<bucket>/snapshots/`. El bucket es privado, versionado y cifrado con
SSE-S3. La Lambda lista el prefijo y lee el objeto más reciente; cachea 60 s en
memoria.

```bash
python -m src.ingest --dry-run              # descarga y valida sin escribir
python -m src.ingest --source open-meteo    # fuerza Open-Meteo
python -m src.ingest --no-upload            # no sube a S3
python -m src.report                        # regenera reports/YYYY-MM-DD.md
```

La tabla `ingestas` deja auditoría de cada ejecución: inicio, fin, estado,
filas escritas, error y snapshot. Si AEMET falla, no se escriben datos
parciales: el fallo se registra y el proceso termina con código 1.

---

## SQL

- Esquema: [`sql/001_schema.sql`](sql/001_schema.sql).
- Vista de media móvil: [`sql/002_view.sql`](sql/002_view.sql).
- Índice y `EXPLAIN ANALYZE`: [`docs/sql.md`](docs/sql.md).

La ingesta es idempotente por `UNIQUE (municipio_id, fecha)` +
`ON CONFLICT DO UPDATE`. Ejecutarla dos veces el mismo día actualiza, no
duplica.

---

## AWS

Guía completa, paso a paso y con verificación:
**[`docs/aws-setup.md`](docs/aws-setup.md)**.

### Probarlo sin cuenta de AWS

El despliegue está verificado contra **AWS Emulator** en `https://127.0.0.1:9297`
(presupuesto, S3, SSM, IAM, Lambda, Function URL y OIDC). Guía:
**[`docs/emulator.md`](docs/emulator.md)**.

```bash
# con el emulador arrancado y sus variables de entorno exportadas
EMULATOR=1 ./scripts/aws_setup.sh
```

El runtime Python del emulador es RustPython y no puede importar
`pydantic-core`; por eso en el emulador se despliega un handler mínimo
(`scripts/emulator/handler.py`) con el mismo contrato JSON. En AWS real se usa
FastAPI + Mangum sin cambios.

### AWS real

Camino corto:

```bash
cp scripts/aws.env.example scripts/aws.env
# edita BUDGET_EMAIL, GITHUB_OWNER, GITHUB_REPO y AEMET_API_KEY
./scripts/aws_setup.sh
```

Crea presupuesto, S3, SSM, IAM, CloudWatch, Lambda + Function URL y los roles
OIDC de GitHub. Después:

```bash
./scripts/github_setup.sh   # secretos y variables con gh
# Añade un revisor en Settings > Environments > production
gh workflow run ingest.yml
```

Destruir todo:

```bash
./scripts/aws_teardown.sh
```

---

## CI/CD

| Workflow | Disparador | Qué hace | Permisos |
|---|---|---|---|
| [`ci.yml`](.github/workflows/ci.yml) | push a `main` y PR | `ruff` + `gitleaks` + `pytest` con PostgreSQL de `docker compose` | `contents: read` |
| [`deploy.yml`](.github/workflows/deploy.yml) | push a `main` que toque `src/api/**` + manual | empaqueta la Lambda, actualiza el código y publica versión | `contents: read`, `id-token: write` |
| [`ingest.yml`](.github/workflows/ingest.yml) | cron 06:00 UTC + manual | ingesta, snapshot en S3 e informe en el job summary | `contents: read`, `id-token: write` |

Sin `AWS_SECRET_ACCESS_KEY`: los workflows piden un token OIDC y lo canjean por
credenciales efímeras. Ver
[`adr/002-oidc-en-vez-de-claves.md`](adr/002-oidc-en-vez-de-claves.md).

### Bloquear el merge si CI falla

`ci.yml` por sí solo no impide fusionar: hay que marcar el job como *required
status check* en GitHub.

`Settings → Branches → Add branch protection rule` (o edita la regla de `main`):

- **Require a pull request before merging.**
- **Require status checks to pass before merging** → busca y selecciona
  `ruff + gitleaks + pytest` (es el `name` del job de `ci.yml`).
- **Require branches to be up to date before merging** (opcional pero
  recomendable).

Con eso, un PR con `ruff`, `gitleaks` o `pytest` en rojo no se puede fusionar
a `main`.

### Secretos y variables

| Tipo | Nombre | Uso |
|---|---|---|
| Secret | `AWS_DEPLOY_ROLE_ARN` | Rol OIDC del workflow de deploy |
| Secret | `AWS_INGEST_ROLE_ARN` | Rol OIDC del workflow de ingesta |
| Secret | `AEMET_API_KEY` | Opcional; sin ella se usa Open-Meteo |
| Variable | `AWS_REGION` | Región de AWS |
| Variable | `LAMBDA_NAME` | Nombre de la función |
| Variable | `SNAPSHOT_BUCKET` | Bucket de snapshots |
| Variable | `SNAPSHOT_PREFIX` | `snapshots/` |
| Variable | `AEMET_PARAM_NAME` | Parámetro SSM de la clave |

---

## Estructura

```
meteo-pipeline/
├── .github/workflows/          # ci, deploy, ingest
├── adr/                        # 5 decisiones técnicas
├── docs/
│   ├── aws-setup.md            # guía de AWS paso a paso
│   ├── emulator.md             # prueba del despliegue en AWS Emulator
│   └── sql.md                  # índice + EXPLAIN ANALYZE
├── infra/
│   ├── budgets/                # budget + notificación
│   └── iam/                    # políticas de mínimo privilegio
├── scripts/
│   ├── local_up.sh             # postgres + migraciones
│   ├── build_lambda.sh         # ZIP cp312/x86_64 reproducible
│   ├── build_lambda_emulator.sh# ZIP mínimo para AWS Emulator
│   ├── emulator/handler.py     # handler compatible con RustPython
│   ├── aws_setup.sh            # aprovisiona AWS
│   ├── aws_teardown.sh         # destruye AWS
│   ├── github_setup.sh         # secretos/variables con gh
│   └── empty_bucket.py         # vacía versiones de S3
├── sql/                        # 001_schema, 002_view
├── src/
│   ├── ingest.py               # orquestación + CLI
│   ├── aemet.py                # cliente AEMET + normalización
│   ├── openmeteo.py            # fallback sin clave
│   ├── http.py                 # reintentos con backoff
│   ├── db.py                   # upserts y auditoría
│   ├── report.py               # informe SQL
│   ├── storage.py              # S3
│   ├── settings.py             # entorno + SSM
│   ├── models.py               # validación Pydantic
│   └── api/
│       ├── main.py             # FastAPI
│       ├── snapshot_store.py   # caché del snapshot
│       ├── lambda_handler.py   # Mangum
│       └── static/
│           └── index.html      # panel visual (HTML + CSS + JS)
├── tests/
├── docker-compose.yml
├── Makefile
└── openapi.json
```

---

## Coste

Objetivo: **0 €**. Solo Lambda, S3, CloudWatch, SSM y Budgets, todos dentro de
sus capas gratuitas para este volumen (un snapshot de ~20 KB al día y unas
pocas peticiones). El presupuesto de 1 USD con alarma al 80 % se crea antes que
cualquier recurso. `scripts/aws_teardown.sh` deja la cuenta limpia.

> Revisa el plan gratuito vigente al abrir la cuenta: desde julio de 2025 las
> cuentas nuevas tienen un plan de 6 meses con créditos.

---

## Seguridad

- Clave de AEMET en GitHub Secrets (CI) y SSM `SecureString` (Lambda). Nunca en
  el código.
- Bucket privado: bloqueo total de acceso público, TLS obligatorio, versionado
  y SSE-S3.
- Rol de la Lambda sin `"Resource": "*"`: los únicos comodines están acotados
  al prefijo `snapshots/` del bucket y al log group de la función.
- Roles OIDC separados para deploy e ingesta, con `sub` restringido a
  `owner/repo` y rama/entorno.
- `gitleaks` en CI rompe el build si se commitea un secreto.
- La API es de solo lectura; el bucket y la base de datos no son públicos.

---

## Demo de 2 minutos

1. **Repositorio y CI (20 s):** enseña el badge verde y la tabla de workflows.
2. **Ingesta (30 s):** `gh workflow run ingest.yml`, abre la ejecución, enseña
   el job summary con la tabla de municipios y el snapshot subido.
3. **S3 (20 s):** `aws s3 ls s3://$BUCKET/snapshots/` y abre el objeto.
4. **API (30 s):** abre `"$FUNCTION_URL/"` en el navegador para enseñar el
   panel; luego `curl "$FUNCTION_URL/municipios"` y
   `curl "$FUNCTION_URL/prediccion/28079"` para el contrato JSON.
5. **Seguridad (20 s):** enseña el `IsPublic: false` del bucket y la política
   IAM sin `*`.

Frase de cierre: *"un fallo real de AEMET (timeout) me obligó a añadir
reintentos con backoff; los tests lo cubren y el pipeline no escribe datos
parciales."*

---

## Criterios de aceptación

- [x] `docker compose up` + `make ingest` funciona siguiendo el README.
- [x] `pytest` pasa en local; `ruff` no reporta errores.
- [x] Esquema, upsert idempotente, vista e informe con `JOIN`.
- [x] API FastAPI con `openapi.json` y 404 documentado.
- [x] Panel visual con buscador y municipios externos en vivo (Open-Meteo).
- [x] 5 ADRs y guía de AWS.
- [x] Despliegue verificado en AWS Emulator: bucket privado, IAM, SSM, Lambda y Function URL.
- [ ] Repositorio público con ≥ 20 commits.
- [ ] `ci.yml` en verde en GitHub (incluye gitleaks).
- [ ] Bucket S3 privado verificado (`IsPublic: false`).
- [ ] Rol de la Lambda sin `"Resource": "*"`.
- [ ] Snapshot real en `s3://<bucket>/snapshots/`.
- [ ] `GET /municipios` y `GET /prediccion/{id}` desde la Function URL.
- [ ] Logs de al menos una invocación en CloudWatch.
- [ ] `aws_teardown.sh` ejecutado al menos una vez.
- [ ] Demo grabada de 2 minutos.

---

## Cómo se defiende en una entrevista

1. **¿Por qué Postgres en el runner y no en RDS?** Coste y caducidad del plan
   gratuito; el runner es reproducible y la Lambda lee de S3.
2. **¿Por qué OIDC y no una access key?** Credenciales efímeras, sin rotación
   manual y sin secretos de larga duración en GitHub.
3. **¿Cómo garantizas que no se duplican datos?** `UNIQUE (municipio_id, fecha)`
   + `ON CONFLICT DO UPDATE`; probado con dos ejecuciones el mismo día.
4. **¿Qué pasa si AEMET devuelve 500?** 3 reintentos con backoff exponencial; si
   persiste, estado `failed`, auditoría y cero escrituras parciales.
5. **¿Cómo evitarías que te cueste dinero?** Budgets + alarma, solo servicios
   con capa gratuita, retención de logs y teardown probado.

---

## ADRs

- [001 — PostgreSQL en el runner, no en RDS](adr/001-postgres-en-runner.md)
- [002 — OIDC en vez de access keys](adr/002-oidc-en-vez-de-claves.md)
- [003 — El snapshot de S3 como contrato](adr/003-snapshot-en-s3.md)
- [004 — Fallback a Open-Meteo](adr/004-fallback-open-meteo.md)
- [005 — Function URL pública](adr/005-function-url-publica.md)

---

## Fases opcionales

1. **Azure:** Blob Storage + Azure Functions + Managed Identity.
2. **Terraform:** migrar bucket, roles y Lambda, con `terraform plan` en el PR.
3. **Observabilidad:** métrica propia + alarma de "0 filas escritas en 24 h".

Cada fase es un commit, no un proyecto nuevo.

---

## Licencia

MIT. Ver [`LICENSE`](LICENSE).
