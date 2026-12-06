# ADR 004 — Fallback a Open-Meteo sin romper el requisito de AEMET

- **Estado:** aceptado
- **Fecha:** 2026-12-06

## Contexto

AEMET OpenData exige solicitar una clave por correo y es conocida por ser
intermitente (timeouts, respuestas 500, URLs temporales que caducan). El
objetivo del proyecto es terminar un pipeline que se ejecute, no pelearse con
una API.

## Decisión

Implementar dos clientes con la misma interfaz de salida (`PrediccionDia`):

1. **AEMET** (`DATA_SOURCE=aemet`): cabecera `api_key`, dos saltos (envelope →
   URL `datos`), reintentos con backoff.
2. **Open-Meteo** (`DATA_SOURCE=open-meteo`): sin clave, 5 peticiones diarias,
   mapeo de códigos WMO a descripciones en español.

`DATA_SOURCE=auto` (por defecto) usa AEMET si `AEMET_API_KEY` está definida y
Open-Meteo en caso contrario. La ingesta, la validación, el esquema SQL y el
snapshot son idénticos en ambos casos.

## Alternativas descartadas

- **Solo AEMET:** el proyecto no arrancaría en una máquina limpia sin clave.
- **Solo Open-Meteo:** incumple el requisito "API pública española con
  autenticación".
- **Datos inventados:** no demuestran nada en una entrevista.

## Consecuencias

- Cualquiera puede clonar el repositorio y ejecutar `make ingest` sin pedir una
  clave.
- El README y el workflow explican cómo activar AEMET; la clave nunca está en
  el código.
- La fuente queda registrada en `ingestas.source` y en `snapshot.source`, así
  que en la demo se ve qué se usó.
- AEMET sigue siendo el camino principal y el que se documenta en el CV.
