-- 002_view.sql — media móvil de 7 días por municipio
-- Usa función de ventana: para cada día promedia ese día y los 6 anteriores.

CREATE OR REPLACE VIEW v_media_7dias AS
SELECT
    p.municipio_id,
    p.fecha,
    p.temp_max,
    p.temp_min,
    p.prob_precipitacion,
    avg(p.temp_max) OVER w AS media_temp_max_7d,
    avg(p.temp_min) OVER w AS media_temp_min_7d,
    avg(p.prob_precipitacion) OVER w AS media_prob_precipitacion_7d
FROM predicciones p
WINDOW w AS (
    PARTITION BY p.municipio_id
    ORDER BY p.fecha
    ROWS BETWEEN 6 PRECEDING AND CURRENT ROW
);
