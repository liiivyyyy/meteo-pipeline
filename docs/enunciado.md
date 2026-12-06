# Enunciado — `meteo-pipeline`: automatización en AWS con GitHub Actions, SQL y APIs

**Tipo:** proyecto de portfolio, individual
**Duración estimada:** 2 semanas (≈ 12–16 h repartidas en 6 sesiones)
**Coste objetivo:** 0 € (dentro de AWS Free Tier + capa gratuita de GitHub)
**Nivel:** junior / ASIR en curso
**Cubre:** AWS · SQL · APIs · CI/CD (GitHub Actions) · scripting (Python/Bash) · gestión de secretos y mínimo privilegio

---

## 1. Contexto y motivación

El puesto de *Técnico/a DevSecOps Junior* (Grupo Digital) y el de *DevOps Engineer* (Panel) piden seis cosas que hoy no están documentadas en el CV: **scripting de sistemas, AWS/Azure, APIs, SQL, pipelines CI/CD y gestión de secretos**. La formación y las prácticas cubren Linux, Docker, Kubernetes y CI/CD de forma parcial, pero no hay ningún artefacto público que lo demuestre.

Este proyecto existe para cerrar esos huecos con **un solo repositorio** que se pueda enseñar en dos minutos y explicar en una entrevista. No es un proyecto de IA ni un producto: es una automatización pequeña, terminada y aburrida, que es exactamente lo que se contrata en un puesto junior de sistemas.

**Regla de honestidad:** mientras no esté construido y ejecutándose, este proyecto no se menciona en el CV. Un bullet se añade solo cuando el repositorio exista, tenga historial de commits y sus workflows en verde.

---

## 2. Objetivo

Construir un repositorio público que, **cada día y sin intervención humana**:

1. Consuma una API pública española con autenticación.
2. Valide y almacene los datos en PostgreSQL.
3. Publique un snapshot en S3.
4. Exponga los datos mediante una API propia desplegada en AWS Lambda.
5. Se despliegue solo, mediante GitHub Actions, con tests que bloquean el merge.

---

## 3. Alcance

**Dentro:**
- Ingesta diaria programada de datos meteorológicos de 5 municipios.
- Esquema SQL con restricciones, índices y una vista.
- API de solo lectura con 2 endpoints.
- Infraestructura mínima en AWS (S3 + Lambda + IAM + CloudWatch + SSM).
- Tres workflows de GitHub Actions: `ci`, `deploy`, `ingest`.
- Documentación: README, diagrama, decisiones técnicas (ADR) y guion de demo.

**Fuera (explícitamente):**
- Frontend o interfaz gráfica.
- Usuarios, autenticación de usuarios finales, datos personales.
- Kubernetes (ya está en el CV; aquí solo añadiría ruido).
- Alta disponibilidad, multi-región, RDS en producción.
- Azure (se cubre en una segunda fase, ver §14).

---

## 4. Arquitectura

```
                    ┌──────────────────────────────┐
   GitHub Actions   │  workflow: ingest (cron 06:00)│
   ───────────────  │  1. pytest                    │
                    │  2. python -m src.ingest      │
                    │  3. docker: postgres:16       │
                    └───────────┬──────────────────┘
                                │
              ┌─────────────────┼──────────────────┐
              ▼                 ▼                  ▼
      ┌──────────────┐  ┌───────────────┐  ┌──────────────┐
      │ AEMET OpenData│ │  PostgreSQL 16│  │   S3 bucket  │
      │  (API + key)  │ │  (contenedor) │  │  snapshots/  │
      └──────────────┘  └───────────────┘  └──────┬───────┘
                                                  │
                    ┌─────────────────────────────▼──────────┐
                    │  Lambda (Python) + Function URL        │
                    │  GET /municipios                       │
                    │  GET /prediccion/{municipio}           │
                    └────────────────────────────────────────┘
                              ▲
                              │ deploy desde GitHub Actions
                    ┌─────────┴──────────┐
                    │  workflow: deploy  │
                    └────────────────────┘
```

**Por qué PostgreSQL en el runner y no en RDS:** RDS consume créditos y, en una cuenta nueva, el plan gratuito caduca a los 6 meses. Un contenedor `postgres:16` en el runner de GitHub es gratis, reproducible y suficiente para demostrar SQL real. La Lambda no toca la base de datos: lee el snapshot de S3.

---

## 5. Requisitos funcionales

| ID | Requisito |
|---|---|
| RF-1 | El sistema descarga la predicción diaria de 5 municipios desde AEMET OpenData. |
| RF-2 | La descarga usa una clave de API que **nunca** aparece en el código ni en el historial de git. |
| RF-3 | Los datos se validan antes de escribirse: fechas ISO, temperaturas numéricas, sin duplicados. |
| RF-4 | La ingesta es **idempotente**: ejecutarla dos veces el mismo día no duplica filas. |
| RF-5 | Cada ejecución deja un registro de auditoría (inicio, fin, estado, filas escritas). |
| RF-6 | Se genera un snapshot `snapshots/YYYY-MM-DD.json` y se sube a S3. |
| RF-7 | La API responde `GET /municipios` con la lista de municipios cargados. |
| RF-8 | La API responde `GET /prediccion/{id}` con la predicción de los próximos 7 días. |
| RF-9 | Si AEMET falla, el proceso reintenta con espera creciente (3 intentos) y termina en estado `failed` sin escribir datos parciales. |

---

## 6. Requisitos técnicos por bloque

### 6.1 AWS (el gap principal)

| Requisito | Detalle |
|---|---|
| S3 | Bucket privado, versionado activado, cifrado SSE-S3, política que bloquea el acceso público. |
| IAM | Un rol para la Lambda con permisos de solo lectura sobre el prefijo `snapshots/` del bucket. **Nada de `*` en las acciones ni en los recursos.** |
| Lambda | Python 3.12, 256 MB, timeout 10 s, expuesta con Function URL. |
| CloudWatch | Log group con retención de 7 días (no infinito). |
| SSM Parameter Store | La API key de AEMET guardada como `SecureString`. La Lambda la lee en tiempo de ejecución. |
| AWS Budgets | Presupuesto de 1 USD con alarma al 80 %. **Se configura antes de crear el primer recurso.** |

### 6.2 SQL

| Requisito | Detalle |
|---|---|
| Esquema | `municipios`, `predicciones`, `ingestas`. Claves primarias y foráneas explícitas. |
| Restricción | `UNIQUE (municipio_id, fecha)` para hacer la ingesta idempotente. |
| Upsert | `INSERT ... ON CONFLICT ... DO UPDATE` en lugar de borrar y reinsertar. |
| Índice | Uno justificado con `EXPLAIN ANALYZE` antes y después. |
| Vista | `v_media_7dias` con función de ventana (`AVG() OVER`). |
| Consulta | Una consulta con `JOIN` + agregación usada por la API o por el informe. |

### 6.3 APIs

| Requisito | Detalle |
|---|---|
| Consumo | Cliente HTTP con `requests`, timeout, reintentos con backoff y manejo de códigos 4xx/5xx. |
| Autenticación | Cabecera `api_key` de AEMET; la clave viene de SSM/entorno, nunca del código. |
| API propia | FastAPI con validación de parámetros (Pydantic) y respuestas 404 documentadas. |
| Contrato | `openapi.json` generado automáticamente y enlazado desde el README. |

### 6.4 CI/CD — GitHub Actions

| Workflow | Disparador | Qué hace |
|---|---|---|
| `ci.yml` | push y pull request | `ruff` + `pytest` + `docker compose up` de Postgres y tests de integración contra él. **Bloquea el merge si falla.** |
| `deploy.yml` | push a `main` (solo `src/api/**`) | Empaqueta la Lambda, la despliega y publica una versión. Requiere aprobación manual (Environment con reviewer). |
| `ingest.yml` | `schedule` (cron 06:00) y `workflow_dispatch` | Ejecuta la ingesta, sube el snapshot a S3 y publica un resumen en el job summary. |

**Regla:** los tres workflows se ejecutan con `permissions:` mínimos (`contents: read`, y `id-token: write` solo donde haga falta). Sin credenciales de larga duración: OIDC contra AWS, no `AWS_SECRET_ACCESS_KEY` estática.

### 6.5 Scripting y sistemas

- Python para la lógica; **al menos un script Bash** (`scripts/local_up.sh`) que levante el entorno con `docker compose`, espere a que Postgres acepte conexiones y aplique migraciones.
- `Makefile` con `make up`, `make test`, `make ingest`, `make down`.

### 6.6 Secretos y mínimo privilegio

- Clave de AEMET: GitHub Secret para CI, SSM `SecureString` para la Lambda.
- Rol OIDC de GitHub → AWS con política que solo permite `lambda:UpdateFunctionCode` sobre **esa** función y `s3:PutObject` sobre **ese** prefijo.
- `gitleaks` en el workflow `ci` para que un secreto commiteado por error rompa el build.

---

## 7. Restricciones

1. **Coste 0.** Nada de EC2 ni RDS. Si algo puede generar coste, se documenta y se destruye con `scripts/aws_teardown.sh`.
2. **Sin datos personales.** Solo datos meteorológicos públicos.
3. **Sin secretos en el repositorio**, nunca, ni en un commit intermedio.
4. **Repositorio público** desde el primer commit (el historial es parte de la prueba).
5. **Todo en español o inglés, pero consistente.** Nombres de código en inglés; README y ADRs en español.

---

## 8. Entregables

```
meteo-pipeline/
├── README.md                  # qué hace, diagrama, demo de 2 min, coste
├── adr/
│   ├── 001-postgres-en-runner.md
│   ├── 002-oidc-en-vez-de-claves.md
│   └── 003-snapshot-en-s3.md
├── .github/workflows/
│   ├── ci.yml
│   ├── deploy.yml
│   └── ingest.yml
├── src/
│   ├── ingest.py              # cliente AEMET + validación
│   ├── db.py                  # conexión, upsert, auditoría
│   ├── api/main.py            # FastAPI
│   └── settings.py            # lectura de entorno/SSM
├── sql/
│   ├── 001_schema.sql
│   └── 002_view.sql
├── scripts/
│   ├── local_up.sh
│   └── aws_teardown.sh
├── tests/
│   ├── test_ingest.py         # con respuesta HTTP simulada
│   └── test_db.py             # integración contra Postgres
├── docker-compose.yml
├── Makefile
└── openapi.json
```

---

## 9. Plan de trabajo

| Sesión | Foco | Resultado al terminar |
|---|---|---|
| 1 (2 h) | Entorno y esquema | `docker compose` levanta Postgres; `sql/001_schema.sql` aplicado a mano; repositorio creado |
| 2 (3 h) | Ingesta | `src/ingest.py` descarga AEMET, valida y hace upsert; tests con respuesta simulada en verde |
| 3 (2 h) | CI | `ci.yml` con ruff + pytest + Postgres de servicio; badge en el README |
| 4 (3 h) | AWS | Bucket, IAM, presupuesto y alarma; snapshot subido a S3 desde el workflow |
| 5 (3 h) | API | FastAPI + Lambda + Function URL; `deploy.yml` con OIDC y aprobación manual |
| 6 (2 h) | Cierre | `ingest.yml` con cron, ADRs, demo grabada de 2 min, teardown probado |

Si en la sesión 2 el cliente de AEMET se atasca más de una hora, se cambia a **Open-Meteo** (sin clave) y se mantiene la clave de AEMET como ejercicio documentado en un ADR. El objetivo es terminar el proyecto, no pelearse con una API.

---

## 10. Criterios de aceptación

El proyecto está terminado cuando **todo** esto es cierto:

- [ ] El repositorio es público y tiene ≥ 20 commits con mensajes legibles.
- [ ] `docker compose up` + `make ingest` funciona en una máquina limpia siguiendo solo el README.
- [ ] `pytest` pasa en local y en CI; `ci.yml` está en verde en el último commit.
- [ ] `ruff` no reporta errores.
- [ ] El bucket S3 es privado (verificado con `aws s3api get-bucket-policy-status`).
- [ ] El rol de la Lambda no tiene ningún `"Resource": "*"` (verificado a ojo y con `iam-policy-check` en el workflow).
- [ ] `gitleaks` está activo y ha pasado al menos una vez tras un commit de prueba con un secreto falso.
- [ ] Existe al menos un snapshot real en `s3://<bucket>/snapshots/`.
- [ ] `GET /municipios` y `GET /prediccion/{id}` responden desde la Function URL.
- [ ] CloudWatch muestra los logs de al menos una invocación.
- [ ] `scripts/aws_teardown.sh` deja la cuenta sin recursos y se ha ejecutado al menos una vez.
- [ ] Existe un ADR por cada decisión no obvia (mínimo 3).
- [ ] Hay una demo grabada de 2 minutos que enseña: workflow en verde → S3 → API respondiendo.

---

## 11. Cómo se defiende en una entrevista

**Historia STAR que produce este proyecto:**

- **Situación:** perfil junior con formación ASIR y prácticas, sin experiencia en cloud ni en automatización.
- **Tarea:** demostrar con algo real que puedo automatizar un proceso completo en AWS.
- **Acción:** pipeline diario que consume una API con autenticación, valida, escribe en PostgreSQL con upsert idempotente, publica en S3 y sirve por Lambda; todo desplegado por GitHub Actions con OIDC y permisos mínimos.
- **Resultado:** cero intervención manual, coste 0 €, y un fallo real de AEMET (timeout) que me obligó a añadir reintentos con backoff.
- **Reflexión:** lo que más me costó no fue el código, fue el IAM; y la decisión de la que más aprendí fue sacar la base de datos del cloud.

**Preguntas que hay que saber responder:**
1. ¿Por qué Postgres en el runner y no en RDS? *(coste y caducidad del plan gratuito; el runner es reproducible)*
2. ¿Por qué OIDC y no una access key? *(credenciales efímeras, sin rotación manual, sin secretos guardados)*
3. ¿Cómo garantizas que la ingesta no duplica datos? *(UNIQUE + ON CONFLICT)*
4. ¿Qué pasa si AEMET devuelve 500? *(reintentos con backoff, estado `failed`, no se escribe nada parcial)*
5. ¿Cómo evitarías que esto te cueste dinero? *(Budgets + alarma + teardown + solo servicios Always Free)*

---

## 12. Riesgos y mitigaciones

| Riesgo | Mitigación |
|---|---|
| AWS cambió el Free Tier en julio de 2025: las cuentas nuevas tienen un plan de 6 meses con créditos (~100 USD + hasta 100 más por actividades), no los 12 meses clásicos. Confirma el límite vigente el día que abras la cuenta. | Presupuesto de 1 USD + alarma al 80 % **antes** de crear recursos; solo Lambda, S3, CloudWatch, SSM y Budgets; teardown script. |
| AEMET es intermitente | Reintentos + fallback a Open-Meteo documentado en un ADR. |
| El IAM se come el tiempo | Empezar con una política amplia en un rol de laboratorio y **reducirla** en un segundo commit, documentando el antes/después. Eso además es la historia de entrevista. |
| Se abandona a la semana 2 | El MVP de la sesión 3 (ingesta local + CI en verde) ya es presentable. Todo lo de AWS es incremental. |
| El proyecto se convierte en "el proyecto de IA" | No. Es ingestión y automatización. Nada de LLMs. |

---

## 13. Qué NO demuestra (y hay que decirlo)

- **Azure.** Este proyecto es solo AWS. Si el puesto pide las dos, la fase 2 (abajo) lo cubre.
- **Kubernetes en producción.** Docker sí; clústeres no.
- **Terraform.** La infraestructura se crea con AWS CLI y scripts. Terraform es la fase 3.
- **Experiencia profesional.** Es un laboratorio propio, y así se presenta: "lo he montado yo", nunca "lo he hecho en producción".

---

## 14. Fases opcionales (solo si el proyecto base está cerrado)

1. **Fase 2 — Azure:** el mismo pipeline con Blob Storage + Azure Functions + Managed Identity. Demuestra que el concepto se transfiere y cubre el requisito de Azure.
2. **Fase 3 — Terraform:** migrar bucket, rol y Lambda a `terraform/`, con `terraform plan` en el PR como comentario automático. Cubre el "deseable" de IaC.
3. **Fase 4 — Observabilidad:** métrica propia en CloudWatch + dashboard + alarma de "0 filas escritas en 24 h". Cubre el requisito de monitorización.

Cada fase es un commit-tipo, no un proyecto nuevo.

---

## 15. Resultado esperado

Al terminar, el CV puede llevar esta línea — **y solo entonces**:

> Automatización de ingesta de datos en AWS: pipeline diario con GitHub Actions que consume una API autenticada, persiste en PostgreSQL con upsert idempotente, publica snapshots en S3 y sirve una API en Lambda; despliegue con OIDC e IAM de mínimo privilegio, coste 0 €.

Y el repositorio, enlazado desde el CV, es la prueba.
