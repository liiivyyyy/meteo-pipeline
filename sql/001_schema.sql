-- 001_schema.sql — esquema base de meteo-pipeline
-- Idempotente: se puede aplicar en cada arranque sin borrar datos.

CREATE TABLE IF NOT EXISTS municipios (
    id          text PRIMARY KEY,
    nombre      text NOT NULL,
    provincia   text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT municipios_id_check CHECK (id ~ '^[0-9]{5}$')
);

CREATE TABLE IF NOT EXISTS ingestas (
    id            bigserial PRIMARY KEY,
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz,
    status        text NOT NULL DEFAULT 'running'
                  CHECK (status IN ('running', 'success', 'failed')),
    source        text NOT NULL,
    rows_written  integer NOT NULL DEFAULT 0 CHECK (rows_written >= 0),
    error         text,
    snapshot_key  text,
    CONSTRAINT ingestas_finish_after_start
        CHECK (finished_at IS NULL OR finished_at >= started_at)
);

CREATE TABLE IF NOT EXISTS predicciones (
    id                   bigserial PRIMARY KEY,
    municipio_id         text NOT NULL
                         REFERENCES municipios (id) ON UPDATE CASCADE ON DELETE CASCADE,
    fecha                date NOT NULL,
    temp_max             numeric(4, 1),
    temp_min             numeric(4, 1),
    prob_precipitacion   smallint,
    humedad_media        smallint,
    viento_kmh           numeric(5, 1),
    descripcion          text,
    actualizado_en       timestamptz NOT NULL DEFAULT now(),
    -- Garantiza la idempotencia de la ingesta: una fila por municipio y día.
    CONSTRAINT predicciones_municipio_fecha_key UNIQUE (municipio_id, fecha),
    CONSTRAINT predicciones_temp_max_check CHECK (temp_max IS NULL OR temp_max BETWEEN -60 AND 60),
    CONSTRAINT predicciones_temp_min_check CHECK (temp_min IS NULL OR temp_min BETWEEN -60 AND 60),
    CONSTRAINT predicciones_temp_order_check
        CHECK (temp_max IS NULL OR temp_min IS NULL OR temp_max >= temp_min),
    CONSTRAINT predicciones_prob_check
        CHECK (prob_precipitacion IS NULL OR prob_precipitacion BETWEEN 0 AND 100),
    CONSTRAINT predicciones_humedad_check
        CHECK (humedad_media IS NULL OR humedad_media BETWEEN 0 AND 100),
    CONSTRAINT predicciones_viento_check
        CHECK (viento_kmh IS NULL OR viento_kmh BETWEEN 0 AND 400)
);

-- Justificado en docs/sql.md con EXPLAIN ANALYZE (antes/después).
-- Acelera los filtros por rango de fechas ("próximos 7 días") e informes.
CREATE INDEX IF NOT EXISTS idx_predicciones_fecha ON predicciones (fecha);

-- Auditoría: consultar las últimas ingestas es una operación frecuente.
CREATE INDEX IF NOT EXISTS idx_ingestas_started_at ON ingestas (started_at DESC);
