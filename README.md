# meteo-pipeline

[![ci](https://github.com/liiivyyyy/meteo-pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/liiivyyyy/meteo-pipeline/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Pipeline de datos meteorológicos que se ejecuta a diario, valida la información de
**AEMET OpenData** (con **Open-Meteo** como alternativa), la persiste en PostgreSQL
mediante un *upsert* idempotente y publica un *snapshot* versionado en S3. Sobre ese
snapshot se sirve una API de solo lectura y un panel web desde **AWS Lambda**, con
despliegue continuo mediante **GitHub Actions + OIDC**.

El objetivo de diseño es doble: **coste cero** dentro de las capas gratuitas de AWS y
**reproducibilidad total**, de forma que cualquier persona pueda clonar el repositorio,
levantar el entorno y ejecutar el pipeline completo en local.

---

## Índice

- [Características](#características)
- [Arquitectura](#arquitectura)
- [Stack](#stack)
- [Inicio rápido](#inicio-rápido)
- [Configuración](#configuración)
- [API](#api)
- [Datos y SQL](#datos-y-sql)
- [Snapshots](#snapshots)
- [Despliegue](#despliegue)
- [CI/CD](#cicd)
- [Tests y calidad](#tests-y-calidad)
- [Seguridad](#seguridad)
- [Coste](#coste)
- [Estructura del proyecto](#estructura-del-proyecto)
- [Decisiones de diseño](#decisiones-de-diseño)
- [Trabajo futuro](#trabajo-futuro)
- [Licencia](#licencia)

---

## Características

- **Ingesta tolerante a fallos.** Cliente HTTP con reintentos y *backoff* exponencial,
  validación con Pydantic y registro de auditoría de cada ejecución. Si la fuente falla,
  no se escriben datos parciales.
- **Idempotencia real.** `UNIQUE (municipio_id, fecha)` + `INSERT ... ON CONFLICT DO UPDATE`:
  ejecutar la ingesta dos veces el mismo día actualiza, no duplica.
- **Buscador de municipios de España.** `/buscar` consulta el maestro de AEMET cuando hay
  clave configurada y cae a Open-Meteo (`countryCode=ES`) cuando no la hay o la fuente falla.
  En ambos casos el resultado se limita a municipios españoles.
- **Panel web operativo.** Búsqueda, altas y bajas de municipios, persistencia de la
  selección en `localStorage`, tema claro/oscuro y tarjetas con predicción en vivo.
- **Contrato de datos estable.** El *snapshot* JSON es el contrato entre la ingesta y la API;
  la Lambda nunca accede directamente a la base de datos.
- **Infraestructura como scripts.** Aprovisionamiento y destrucción de todos los recursos
  con AWS CLI, incluidos IAM de mínimo privilegio, Budgets y parámetros `SecureString`.
- **CI/CD sin secretos de larga duración.** OIDC canjea identidad de GitHub por
  credenciales efímeras de AWS; `gitleaks` bloquea cualquier secreto commiteado.

---

## Arquitectura

```
                    ┌──────────────────────────────────────────┐
   GitHub Actions   │  ingest.yml  (cron 06:00 UTC)            │
   ───────────────  │  1. ruff / gitleaks / pytest             │
                    │  2. postgres:16 (docker compose)         │
                    │  3. python -m src.ingest                 │
                    └───────────────┬──────────────────────────┘
                                    │
              ┌─────────────────────┼───────────────────────┐
              ▼                     ▼                       ▼
      ┌──────────────┐     ┌────────────────┐      ┌─────────────────┐
      │ AEMET /      │     │ PostgreSQL 16  │      │ S3 privado      │
      │ Open-Meteo   │     │ upsert + audit │      │ versionado      │
      └──────────────┘     └────────────────┘      │ snapshots/*.json│
                                                   └────────┬────────┘
                                                            │
                    ┌───────────────────────────────────────▼──────────┐
                    │  Lambda Python 3.12 + Function URL                │
                    │  GET /                  panel web                 │
                    │  GET /municipios        snapshot                  │
                    │  GET /prediccion/{id}   7 días                    │
                    │  GET /buscar            AEMET / Open-Meteo        │
                    │  GET /prediccion-externa coordenadas (en vivo)    │
                    │  GET /health            estado del snapshot       │
                    └───────────────────────▲──────────────────────────┘
                                            │ deploy.yml (OIDC + aprobación)
                                      GitHub Actions
```

**Decisiones clave**

- **PostgreSQL en el runner, no en RDS.** El pipeline necesita una base real para demostrar
  el modelo relacional, pero la Lambda no la consume: lee el snapshot. Esto mantiene el coste
  en cero y elimina la dependencia de un servicio gestionado.
- **S3 como contrato.** El snapshot es inmutable, versionado y privado; la API solo lo lee.
  Así la ingesta y la capa de servicio evolucionan de forma independiente.
- **Búsqueda con *fallback*.** AEMET aporta el catálogo oficial de municipios; Open-Meteo
  garantiza que la búsqueda siga funcionando sin clave o ante una caída de AEMET.

Detalle completo en [`adr/`](adr/).

---

## Stack

| Capa | Tecnología |
|---|---|
| Lenguaje | Python 3.12 |
| Ingesta | `httpx`, Pydantic v2, backoff propio |
| Base de datos | PostgreSQL 16 (Docker Compose) |
| API | FastAPI + Uvicorn + Mangum |
| Almacenamiento | Amazon S3 (privado, versionado, SSE-S3) |
| Cómputo | AWS Lambda (Python 3.12, x86_64) + Function URL |
| Configuración | Variables de entorno + SSM `SecureString` |
| CI/CD | GitHub Actions, OIDC, `gitleaks`, `ruff`, `pytest` |
| Calidad | Ruff, Pytest, cobertura de casos de error |

---

## Inicio rápido

Requisitos: **Python 3.12+**, **Docker con Compose** y **`make`**.

```bash
git clone https://github.com/liiivyyyy/meteo-pipeline.git
cd meteo-pipeline

make setup     # crea .venv e instala dependencias
make up        # levanta postgres:16 y aplica migraciones
make ingest    # descarga, valida, hace upsert y publica snapshot + informe
make api       # http://127.0.0.1:8000/docs
```

`make ingest` usa **Open-Meteo** si no hay clave de AEMET. Para ingerir desde AEMET:

```bash
export AEMET_API_KEY="tu-clave"   # nunca la commitees
make ingest
```

Abre `http://127.0.0.1:8000/` para el panel: busca por nombre, provincia o código INE y
añade o quita municipios de la vista. Si el municipio no está en el snapshot, se carga
**en vivo** desde Open-Meteo y la tarjeta queda marcada como tal.

> `make` exporta `DATABASE_URL` por defecto. El código **no** carga `.env`
> automáticamente: exporta las variables o pásalas en el comando.

---

## Configuración

Referencia completa en [`.env.example`](.env.example).

| Variable | Por defecto | Descripción |
|---|---|---|
| `DATABASE_URL` | `postgresql://meteo:meteo@localhost:5432/meteo` | Conexión a PostgreSQL |
| `DATA_SOURCE` | `auto` | `aemet`, `open-meteo` o `auto` (AEMET si hay clave) |
| `AEMET_API_KEY` | — | Clave de AEMET OpenData |
| `AEMET_PARAM_NAME` | — | Parámetro SSM alternativo para la clave |
| `SNAPSHOT_BUCKET` | — | Bucket S3 de snapshots |
| `SNAPSHOT_PREFIX` | `snapshots/` | Prefijo dentro del bucket |
| `SNAPSHOT_FILE` | — | Snapshot local concreto; vacío = el más reciente |
| `SNAPSHOT_DIR` | `snapshots` | Directorio local de snapshots |
| `AWS_REGION` | `eu-west-1` | Región de AWS |

La clave de AEMET se resuelve primero desde el entorno y, si no existe, desde SSM
`SecureString` (útil en Lambda, donde no hay variables sensibles).

---

## API

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/` | Panel visual HTML |
| `GET` | `/municipios` | Municipios del último snapshot |
| `GET` | `/prediccion/{municipio_id}` | Próximos 7 días; `404` si no existe |
| `GET` | `/buscar?q=...` | Busca municipios de España (AEMET si hay clave; si no, Open-Meteo) |
| `GET` | `/prediccion-externa` | Predicción en vivo por coordenadas (Open-Meteo) |
| `GET` | `/health` | Estado del snapshot y de la configuración |
| `GET` | `/docs` | Swagger UI |
| `GET` | `/openapi.json` | Contrato OpenAPI (también en [`openapi.json`](openapi.json)) |

```bash
curl http://127.0.0.1:8000/municipios
curl http://127.0.0.1:8000/prediccion/28079
curl "http://127.0.0.1:8000/buscar?q=madrid"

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

Municipios cubiertos por defecto: Madrid (`28079`), Barcelona (`08019`), Valencia
(`46250`), Sevilla (`41091`) y Zaragoza (`50297`).

---

## Datos y SQL

- Esquema relacional: [`sql/001_schema.sql`](sql/001_schema.sql).
- Vista de media móvil: [`sql/002_view.sql`](sql/002_view.sql).
- Justificación del índice y `EXPLAIN ANALYZE`: [`docs/sql.md`](docs/sql.md).

El esquema incluye claves foráneas, restricciones `CHECK`, unicidad por
`(municipio_id, fecha)` y una tabla de auditoría de ingestas. La vista de media móvil
usa funciones de ventana; el informe combina `JOIN` y agregaciones.

---

## Snapshots

Cada ejecución escribe `snapshots/YYYY-MM-DD.json` y lo sube a
`s3://<bucket>/snapshots/`. El bucket es privado, versionado y cifrado con SSE-S3.
La Lambda lista el prefijo, lee el objeto más reciente y lo cachea 60 s en memoria.

```bash
python -m src.ingest --dry-run              # descarga y valida sin escribir
python -m src.ingest --source open-meteo    # fuerza Open-Meteo
python -m src.ingest --no-upload            # no sube a S3
python -m src.report                        # regenera reports/YYYY-MM-DD.md
```

La tabla `ingestas` conserva inicio, fin, estado, filas escritas, error y snapshot de
cada ejecución.

---

## Despliegue

### Sin cuenta de AWS (AWS Emulator)

El proyecto está verificado de extremo a extremo contra **AWS Emulator** en
`https://127.0.0.1:9297`: Budgets, S3, SSM, IAM, Lambda, Function URL y OIDC.
Guía: **[`docs/emulator.md`](docs/emulator.md)**.

```bash
# con el emulador arrancado y sus variables exportadas
EMULATOR=1 ./scripts/aws_setup.sh
```

El runtime Python del emulador es RustPython y no puede importar `pydantic-core`; por eso
se despliega un handler mínimo compatible (`scripts/emulator/handler.py`) con el mismo
contrato JSON. En AWS real se usa FastAPI + Mangum sin cambios.

### AWS real

Guía detallada: **[`docs/aws-setup.md`](docs/aws-setup.md)**. Camino corto:

```bash
cp scripts/aws.env.example scripts/aws.env
# edita BUDGET_EMAIL, GITHUB_OWNER, GITHUB_REPO y AEMET_API_KEY
./scripts/aws_setup.sh
```

El script crea presupuesto, bucket S3, parámetro SSM, roles IAM, grupo de CloudWatch,
Lambda con Function URL y los roles OIDC de GitHub. Después:

```bash
./scripts/github_setup.sh   # secretos y variables con gh
# añade un revisor en Settings > Environments > production
gh workflow run ingest.yml
```

Para destruir todos los recursos:

```bash
./scripts/aws_teardown.sh
```

---

## CI/CD

| Workflow | Disparador | Qué hace | Permisos |
|---|---|---|---|
| [`ci.yml`](.github/workflows/ci.yml) | push a `main` y PR | `ruff` + `gitleaks` + `pytest` con PostgreSQL de Compose | `contents: read` |
| [`deploy.yml`](.github/workflows/deploy.yml) | push a `main` que toque `src/api/**` + manual | empaqueta la Lambda, actualiza el código y publica versión | `contents: read`, `id-token: write` |
| [`ingest.yml`](.github/workflows/ingest.yml) | cron 06:00 UTC + manual | ingesta, snapshot en S3 e informe en el job summary | `contents: read`, `id-token: write` |

No se usa `AWS_SECRET_ACCESS_KEY`: cada workflow solicita un token OIDC y lo canjea por
credenciales efímeras. Ver [`adr/002-oidc-en-vez-de-claves.md`](adr/002-oidc-en-vez-de-claves.md).

Para impedir merges con CI en rojo, marca el job `ruff + gitleaks + pytest` como
*required status check* en `Settings → Branches`.

### Secretos y variables

| Tipo | Nombre | Uso |
|---|---|---|
| Secret | `AWS_DEPLOY_ROLE_ARN` | Rol OIDC del workflow de deploy |
| Secret | `AWS_INGEST_ROLE_ARN` | Rol OIDC del workflow de ingesta |
| Secret | `AEMET_API_KEY` | Opcional; sin ella se usa Open-Meteo |
| Variable | `AWS_REGION` | Región de AWS |
| Variable | `LAMBDA_NAME` | Nombre de la función |
| Variable | `SNAPSHOT_BUCKET` | Bucket de snapshots |
| Variable | `SNAPSHOT_PREFIX` | Prefijo de snapshots |
| Variable | `AEMET_PARAM_NAME` | Parámetro SSM de la clave |

---

## Tests y calidad

```bash
make up
make test      # unitarios + integración contra PostgreSQL
make lint      # ruff
```

Actualmente pasan **36 tests**. Sin `DATABASE_URL`, los tests de integración se omiten y
el resto se ejecuta igual. La suite cubre, entre otros casos: reintentos con backoff,
respuestas inválidas de AEMET, idempotencia del upsert, contrato de la API, búsqueda
restringida a España, uso de AEMET con clave y *fallback* a Open-Meteo si falla.

---

## Seguridad

- Clave de AEMET en GitHub Secrets (CI) y SSM `SecureString` (Lambda). Nunca en el código.
- Bucket privado con bloqueo total de acceso público, TLS obligatorio, versionado y SSE-S3.
- Rol de la Lambda sin `"Resource": "*"`; los comodines están acotados al prefijo
  `snapshots/` y al *log group* de la función.
- Roles OIDC separados para despliegue e ingesta, con `sub` restringido a `owner/repo`
  y rama/entorno.
- `gitleaks` en CI rompe el build si se commitea un secreto.
- La API es de solo lectura; ni el bucket ni la base de datos son públicos.

---

## Coste

Objetivo: **0 €**. Solo se usan Lambda, S3, CloudWatch, SSM y Budgets, todos dentro de sus
capas gratuitas para este volumen (un snapshot de ~20 KB al día y unas pocas peticiones).
El presupuesto de 1 USD con alarma al 80 % se crea **antes** que cualquier recurso, y
`scripts/aws_teardown.sh` deja la cuenta limpia.

---

## Estructura del proyecto

```
meteo-pipeline/
├── .github/workflows/          # ci, deploy, ingest
├── adr/                        # decisiones de arquitectura
├── docs/
│   ├── aws-setup.md            # guía de AWS paso a paso
│   ├── emulator.md             # despliegue en AWS Emulator
│   └── sql.md                  # índice + EXPLAIN ANALYZE
├── infra/
│   ├── budgets/                # presupuesto + notificación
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
│       ├── external.py         # búsqueda y predicción externas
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

## Decisiones de diseño

- [001 — PostgreSQL en el runner, no en RDS](adr/001-postgres-en-runner.md)
- [002 — OIDC en vez de access keys](adr/002-oidc-en-vez-de-claves.md)
- [003 — El snapshot de S3 como contrato](adr/003-snapshot-en-s3.md)
- [004 — Fallback a Open-Meteo](adr/004-fallback-open-meteo.md)
- [005 — Function URL pública](adr/005-function-url-publica.md)

---

## Trabajo futuro

- Predicción externa servida por AEMET cuando el municipio provenga de su catálogo,
  manteniendo Open-Meteo como *fallback*.
- Migración de la infraestructura a Terraform con `terraform plan` en cada PR.
- Observabilidad: métrica propia y alarma de "0 filas escritas en 24 h".
- Despliegue alternativo en Azure (Blob Storage + Functions + Managed Identity).

---

## Licencia

MIT. Ver [`LICENSE`](LICENSE).
