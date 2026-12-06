# ADR 001 — PostgreSQL en el runner, no en RDS

- **Estado:** aceptado
- **Fecha:** 2026-12-06

## Contexto

El proyecto necesita demostrar SQL real (esquema, restricciones, upsert,
índices y vistas) pero el objetivo de coste es 0 €. RDS no entra en la capa
gratuita permanente: las cuentas nuevas de AWS tienen un plan de 6 meses y,
además, una instancia RDS encendida consume crédito y horas.

La Lambda que sirve la API **no necesita consultar la base de datos**: puede
leer un snapshot JSON de S3.

## Decisión

PostgreSQL 16 corre en un contenedor dentro del runner de GitHub Actions
(`docker compose up -d postgres`). La ingesta escribe ahí, ejecuta las
consultas del informe y publica el snapshot en S3. La base desaparece con el
runner.

## Alternativas descartadas

- **RDS PostgreSQL:** coste y caducidad del plan gratuito; además obliga a
  lidiar con VPC, subredes y security groups para un proyecto de 2 semanas.
- **SQLite:** no demuestra PostgreSQL (tipos, `ON CONFLICT`, funciones de
  ventana, `EXPLAIN ANALYZE`).
- **Neon/Supabase gratuitos:** añaden una dependencia externa y un secreto más;
  no aportan nada al objetivo de aprender AWS.

## Consecuencias

- La base no persiste entre ejecuciones: es un *scratchpad* de demostración.
  La fuente de verdad que consume la API es `s3://<bucket>/snapshots/`.
- El workflow de CI y el de ingesta arrancan PostgreSQL de la misma forma, así
  que lo que se prueba es lo que se ejecuta.
- Si en el futuro se necesita persistencia, se cambia `DATABASE_URL` por RDS o
  Aurora Serverless y **no cambia ni el esquema ni el código** de ingesta.
