# ADR 002 — OIDC de GitHub Actions en vez de access keys

- **Estado:** aceptado
- **Fecha:** 2026-12-06

## Contexto

Los workflows necesitan hablar con AWS (subir el snapshot a S3 y actualizar la
Lambda). La forma rápida es crear un usuario IAM con una access key y guardarla
como `AWS_SECRET_ACCESS_KEY` en GitHub Secrets. Esa clave:

- no caduca por defecto;
- hay que rotarla a mano;
- si se filtra, da acceso hasta que alguien la desactive;
- queda guardada en un tercero (GitHub).

## Decisión

Usar el proveedor OIDC de GitHub (`token.actions.githubusercontent.com`) y dos
roles IAM con confianza restringida:

| Rol | `sub` permitido | Permisos |
|---|---|---|
| `meteo-pipeline-github-deploy` | `repo:OWNER/REPO:ref:refs/heads/main` y `repo:OWNER/REPO:environment:production` | `lambda:UpdateFunctionCode`, `lambda:PublishVersion`, `lambda:GetFunction`, `lambda:GetFunctionConfiguration` sobre **esa** función |
| `meteo-pipeline-github-ingest` | `repo:OWNER/REPO:ref:refs/heads/main` | `s3:PutObject` sobre `arn:aws:s3:::BUCKET/snapshots/*` |

El workflow pide un token efímero con `permissions: id-token: write` y
`aws-actions/configure-aws-credentials` lo intercambia por credenciales de
STS que duran minutos.

## Alternativas descartadas

- **Access key estática:** es el antipatrón que el proyecto quiere demostrar
  que se evita.
- **Usuario IAM + clave rotada por Lambda:** más piezas y más superficie de
  error para el mismo resultado.

## Consecuencias

- No hay ninguna credencial de AWS de larga duración en GitHub.
- Si se cambia el nombre del repositorio, hay que actualizar el `sub` de los
  roles (el script `aws_setup.sh` lo regenera).
- El job de deploy usa el entorno `production` con *required reviewers*: el
  `sub` pasa a ser `environment:production` y por eso la política de confianza
  acepta ambos valores.
- El job de ingesta no usa entorno (los workflows programados no deben esperar
  aprobación manual); por eso su rol solo confía en la rama `main`.
