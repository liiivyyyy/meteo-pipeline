# SQL: esquema, idempotencia e índice justificado

## Esquema

```
municipios (id PK, nombre, provincia)
    │ 1
    │
    │ N
predicciones (id PK, municipio_id FK, fecha, ..., UNIQUE (municipio_id, fecha))
ingestas (id PK, started_at, finished_at, status, source, rows_written, error, snapshot_key)
```

- `predicciones` tiene `UNIQUE (municipio_id, fecha)`: es la garantía física de
  que dos ingestas del mismo día no duplican filas.
- Los `CHECK` validan rangos (temperaturas, probabilidad y humedad 0–100,
  viento 0–400) y que `temp_max >= temp_min`.
- `ingestas` deja una fila por ejecución con estado `running → success|failed`.

## Upsert idempotente

```sql
INSERT INTO predicciones (...)
VALUES (...)
ON CONFLICT (municipio_id, fecha) DO UPDATE
   SET temp_max = EXCLUDED.temp_max,
       ...
       actualizado_en = now();
```

No se borra y se reinserta: se actualiza la fila existente. Así se conserva el
`id`, no se disparan cascadas y la operación es segura si el workflow se
reejecuta.

## Índice: `idx_predicciones_fecha`

El caso de uso real es "la predicción de los próximos 7 días", es decir, un
rango muy selectivo sobre `fecha`. Se midió con 200 000 filas (100 municipios ×
2 000 días) en PostgreSQL 16:

```sql
EXPLAIN (ANALYZE, BUFFERS)
SELECT count(*), round(avg(temp_max)::numeric, 1)
  FROM predicciones
 WHERE fecha >= DATE '2025-06-16';   -- últimos 7 días del dataset
```

### Sin índice

```
Seq Scan on predicciones  (cost=0.00..4773.00 rows=725 width=5)
                          (actual time=10.609..11.727 rows=700 loops=1)
  Filter: (fecha >= '2025-06-16'::date)
  Rows Removed by Filter: 199300
  Buffers: shared hit=2273
Execution Time: 12.966 ms
```

### Con índice

```
Index Scan using idx_predicciones_fecha on predicciones
  (cost=0.29..28.98 rows=725 width=5)
  (actual time=0.005..1.197 rows=700 loops=1)
  Index Cond: (fecha >= '2025-06-16'::date)
  Buffers: shared hit=11
Execution Time: 2.476 ms
```

**Resultado:** 5,2× menos tiempo y ~200× menos páginas leídas (11 frente a
2 273). Con datos en caché; en disco la diferencia suele ser mayor.

### Matiz honesto

Para un rango amplio (por ejemplo, 8,6 % de la tabla), el planificador puede
preferir un *seq scan* paralelo. En esa prueba el índice no aportó ventaja.
Por eso el índice se justifica para el patrón real (últimos días), no como
"índice porque sí".

También existe `idx_ingestas_started_at (started_at DESC)` porque la consulta
de auditoría más frecuente es "las últimas N ingestas".

## Vista `v_media_7dias`

```sql
CREATE OR REPLACE VIEW v_media_7dias AS
SELECT
    p.municipio_id,
    p.fecha,
    avg(p.temp_max) OVER w AS media_temp_max_7d,
    avg(p.temp_min) OVER w AS media_temp_min_7d,
    avg(p.prob_precipitacion) OVER w AS media_prob_precipitacion_7d
FROM predicciones p
WINDOW w AS (
    PARTITION BY p.municipio_id
    ORDER BY p.fecha
    ROWS BETWEEN 6 PRECEDING AND CURRENT ROW
);
```

Es una función de ventana: para cada día promedia ese día y los 6 anteriores
del mismo municipio. La usa el informe diario (`src/report.py`).

## Consulta con JOIN + agregación

La genera `src/report.py` y se publica en el resumen del job de ingesta:

```sql
SELECT m.id, m.nombre, m.provincia,
       count(*) AS dias,
       round(avg(p.temp_max)::numeric, 1) AS temp_max_media,
       round(avg(p.temp_min)::numeric, 1) AS temp_min_media,
       round(avg(p.prob_precipitacion)::numeric, 0) AS prob_precipitacion_media
  FROM municipios m
  JOIN predicciones p ON p.municipio_id = m.id
 WHERE p.fecha >= CURRENT_DATE
 GROUP BY m.id, m.nombre, m.provincia
 ORDER BY m.nombre;
```

## Reproducir la medición

En una base desechable (no en la de desarrollo):

```bash
docker compose exec -T postgres createdb -U meteo meteo_bench
docker compose exec -T postgres psql -U meteo -d meteo_bench < sql/001_schema.sql

docker compose exec -T postgres psql -U meteo -d meteo_bench <<'SQL'
INSERT INTO municipios (id, nombre, provincia)
SELECT lpad(g::text, 5, '0'), 'Municipio ' || g, 'Provincia ' || g
FROM generate_series(1, 100) AS g;

INSERT INTO predicciones (municipio_id, fecha, temp_max, temp_min)
SELECT m.id, DATE '2020-01-01' + (g - 1), 10 + (g % 10), 5
FROM municipios m CROSS JOIN generate_series(1, 2000) AS g;

ANALYZE predicciones;
SQL
```

Después, `EXPLAIN (ANALYZE, BUFFERS)` con y sin el índice (`DROP INDEX
idx_predicciones_fecha` / `CREATE INDEX ...`).
