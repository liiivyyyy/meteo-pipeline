"""Acceso a PostgreSQL: migraciones, upserts y auditoría de ingestas."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from src.models import Municipio, PrediccionDia

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"


def connect(dsn: str) -> psycopg.Connection:
    return psycopg.connect(dsn, row_factory=dict_row)


def apply_migrations(conn: psycopg.Connection, sql_dir: str | Path = SQL_DIR) -> list[str]:
    """Aplica los .sql en orden alfabético. Son idempotentes."""
    applied: list[str] = []
    for path in sorted(Path(sql_dir).glob("*.sql")):
        conn.execute(path.read_text(encoding="utf-8"))
        applied.append(path.name)
    conn.commit()
    return applied


def start_ingesta(conn: psycopg.Connection, source: str) -> int:
    row = conn.execute(
        """
        INSERT INTO ingestas (started_at, status, source)
        VALUES (now(), 'running', %s)
        RETURNING id
        """,
        (source,),
    ).fetchone()
    if row is None:
        raise RuntimeError("No se pudo crear el registro de auditoría")
    conn.commit()
    return int(row["id"])


def finish_ingesta(
    conn: psycopg.Connection,
    ingesta_id: int,
    *,
    status: str,
    rows_written: int,
    error: str | None = None,
    snapshot_key: str | None = None,
) -> None:
    if status not in {"success", "failed"}:
        raise ValueError(f"Estado de ingesta no válido: {status}")
    conn.execute(
        """
        UPDATE ingestas
           SET finished_at = now(),
               status = %s,
               rows_written = %s,
               error = %s,
               snapshot_key = COALESCE(%s, snapshot_key)
         WHERE id = %s
        """,
        (status, rows_written, error[:4000] if error else None, snapshot_key, ingesta_id),
    )
    conn.commit()


def upsert_municipios(conn: psycopg.Connection, municipios: list[Municipio]) -> int:
    if not municipios:
        return 0
    with conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO municipios (id, nombre, provincia)
            VALUES (%(id)s, %(nombre)s, %(provincia)s)
            ON CONFLICT (id) DO UPDATE
               SET nombre = EXCLUDED.nombre,
                   provincia = EXCLUDED.provincia
            """,
            [municipio.model_dump() for municipio in municipios],
        )
    return len(municipios)


def upsert_predicciones(conn: psycopg.Connection, predicciones: list[PrediccionDia]) -> int:
    if not predicciones:
        return 0
    with conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO predicciones (
                municipio_id, fecha, temp_max, temp_min, prob_precipitacion,
                humedad_media, viento_kmh, descripcion
            )
            VALUES (
                %(municipio_id)s, %(fecha)s, %(temp_max)s, %(temp_min)s, %(prob_precipitacion)s,
                %(humedad_media)s, %(viento_kmh)s, %(descripcion)s
            )
            ON CONFLICT (municipio_id, fecha) DO UPDATE
               SET temp_max = EXCLUDED.temp_max,
                   temp_min = EXCLUDED.temp_min,
                   prob_precipitacion = EXCLUDED.prob_precipitacion,
                   humedad_media = EXCLUDED.humedad_media,
                   viento_kmh = EXCLUDED.viento_kmh,
                   descripcion = EXCLUDED.descripcion,
                   actualizado_en = now()
            """,
            [p.model_dump(mode="python") for p in predicciones],
        )
    return len(predicciones)


def fetch_municipios(conn: psycopg.Connection) -> list[dict[str, Any]]:
    return conn.execute(
        "SELECT id, nombre, provincia FROM municipios ORDER BY nombre"
    ).fetchall()


def fetch_predicciones(
    conn: psycopg.Connection, municipio_id: str, *, days: int = 7
) -> list[dict[str, Any]]:
    return conn.execute(
        """
        SELECT municipio_id, fecha, temp_max, temp_min, prob_precipitacion,
               humedad_media, viento_kmh, descripcion
          FROM predicciones
         WHERE municipio_id = %s
         ORDER BY fecha
         LIMIT %s
        """,
        (municipio_id, days),
    ).fetchall()


def count_predicciones(conn: psycopg.Connection) -> int:
    row = conn.execute("SELECT count(*) AS total FROM predicciones").fetchone()
    return int(row["total"]) if row else 0
