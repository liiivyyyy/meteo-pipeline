# ADR 005 — Function URL pública y de solo lectura

- **Estado:** aceptado
- **Fecha:** 2026-12-06

## Contexto

La demo de 2 minutos necesita que cualquiera pueda abrir dos URLs y ver los
datos. Poner autenticación en la API obligaría a firmar peticiones SigV4 o a
montar Cognito/API Gateway, lo que añade piezas y coste para unos datos que ya
son públicos.

## Decisión

Exponer la Lambda con una **Function URL con `AuthType=NONE`**. La API:

- solo tiene endpoints `GET` (`/municipios`, `/prediccion/{id}`, `/health`);
- no acepta escrituras ni parámetros que toquen la base de datos;
- lee un snapshot de un bucket privado;
- no devuelve secretos (solo un booleano en `/health`).

## Riesgos y mitigaciones

| Riesgo | Mitigación |
|---|---|
| Alguien abusa de la URL y genera coste | Datos de solo lectura, respuestas pequeñas, tope de 256 MB y 10 s; opcionalmente `ReservedConcurrentExecutions=2` y un budget con alarma |
| Enumeración de municipios | Solo hay 5 IDs públicos del INE; no hay datos personales |
| Fuga de la clave de AEMET | La Lambda solo la lee de SSM; nunca se serializa ni se registra |

## Alternativas descartadas

- **API Gateway + IAM:** más coste y complejidad; la demo necesitaría firmar.
- **Cognito:** no hay usuarios finales (fuera de alcance).
- **Function URL con `AWS_IAM`:** obliga a SigV4 en la demo y complica el `curl`.

## Consecuencias

- La URL es un punto público que hay que borrar con `aws_teardown.sh`.
- Si el proyecto evoluciona a algo con escrituras o datos sensibles, este ADR
  se sustituye por API Gateway + autenticación.
