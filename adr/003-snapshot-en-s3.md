# ADR 003 — El snapshot de S3 es el contrato entre ingesta y API

- **Estado:** aceptado
- **Fecha:** 2026-12-06

## Contexto

La ingesta corre en GitHub Actions y la API en Lambda. Si la Lambda consultara
PostgreSQL, necesitaría red, credenciales y una base siempre encendida, lo que
rompe el objetivo de coste 0 y añade una dependencia frágil entre dos sistemas
que no se ejecutan al mismo tiempo.

## Decisión

Cada ingesta genera `snapshots/YYYY-MM-DD.json` con **todos** los municipios y
días, lo sube a un bucket S3 privado y versionado, y la Lambda lee el snapshot
más reciente (`ListBucket` + `GetObject` sobre el prefijo `snapshots/`).

El snapshot es un contrato explícito, validado con Pydantic en ambos extremos:

```json
{
  "generated_at": "2026-12-06T06:03:11Z",
  "source": "aemet",
  "municipios": [{ "id": "28079", "nombre": "Madrid", "provincia": "Madrid" }],
  "predicciones": [
    {
      "municipio_id": "28079",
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

## Alternativas descartadas

- **Lambda contra RDS:** coste, VPC y base encendida 24/7.
- **Lambda contra una API de solo lectura de Postgres:** añade un servicio más.
- **Snapshot por municipio:** más objetos y más llamadas; 5 municipios caben de
  sobra en un JSON de pocos KB.
- **S3 público:** el bucket es privado y la Lambda accede con su rol. La única
  superficie pública es la Function URL.

## Consecuencias

- La API es de solo lectura y no depende de que la ingesta esté viva en ese
  instante.
- El bucket tiene versionado: cada ejecución deja una versión nueva del objeto
  y se puede recuperar un snapshot anterior.
- La Lambda cachea el snapshot 60 s en memoria para no listar S3 en cada
  petición.
- El coste es despreciable: pocos KB al día y lecturas dentro de la capa
  gratuita.
