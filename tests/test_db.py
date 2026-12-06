from __future__ import annotations

from datetime import date, timedelta

from src import db, report
from src.models import Municipio, PrediccionDia

MUNICIPIO = Municipio(id="28079", nombre="Madrid", provincia="Madrid")


def prediccion(fecha: date, temp_max: float, temp_min: float = 1.0) -> PrediccionDia:
    return PrediccionDia(
        municipio_id="28079",
        fecha=fecha,
        temp_max=temp_max,
        temp_min=temp_min,
        prob_precipitacion=10,
        humedad_media=50,
        viento_kmh=12.5,
        descripcion="Despejado",
    )


def test_upsert_es_idempotente(conn):
    db.upsert_municipios(conn, [MUNICIPIO])
    filas = [
        prediccion(date(2026, 12, 6), 10),
        prediccion(date(2026, 12, 7), 11),
    ]
    assert db.upsert_predicciones(conn, filas) == 2
    conn.commit()
    assert db.count_predicciones(conn) == 2

    # Segunda ejecución el mismo día: actualiza, no duplica.
    assert db.upsert_predicciones(conn, [prediccion(date(2026, 12, 6), 12.5)]) == 1
    conn.commit()

    assert db.count_predicciones(conn) == 2
    guardadas = db.fetch_predicciones(conn, "28079")
    assert float(guardadas[0]["temp_max"]) == 12.5


def test_auditoria_de_ingesta(conn):
    ingesta_id = db.start_ingesta(conn, "aemet")

    en_curso = conn.execute("SELECT status, finished_at FROM ingestas WHERE id = %s", (ingesta_id,)).fetchone()
    assert en_curso["status"] == "running"
    assert en_curso["finished_at"] is None

    db.finish_ingesta(
        conn,
        ingesta_id,
        status="success",
        rows_written=7,
        snapshot_key="snapshots/2026-12-06.json",
    )

    cerrada = conn.execute("SELECT * FROM ingestas WHERE id = %s", (ingesta_id,)).fetchone()
    assert cerrada["status"] == "success"
    assert cerrada["rows_written"] == 7
    assert cerrada["finished_at"] is not None
    assert cerrada["snapshot_key"] == "snapshots/2026-12-06.json"


def test_auditoria_de_fallo(conn):
    ingesta_id = db.start_ingesta(conn, "aemet")
    db.finish_ingesta(
        conn, ingesta_id, status="failed", rows_written=0, error="timeout de AEMET"
    )

    fila = conn.execute("SELECT * FROM ingestas WHERE id = %s", (ingesta_id,)).fetchone()
    assert fila["status"] == "failed"
    assert "timeout" in fila["error"]


def test_vista_media_movil_7_dias(conn):
    db.upsert_municipios(conn, [MUNICIPIO])
    inicio = date(2026, 12, 1)
    dias = [prediccion(inicio + timedelta(days=i), 10 + i) for i in range(8)]
    db.upsert_predicciones(conn, dias)
    conn.commit()

    filas = conn.execute(
        "SELECT * FROM v_media_7dias WHERE municipio_id = %s ORDER BY fecha", ("28079",)
    ).fetchall()

    assert len(filas) == 8
    # El último día promedia 11..17 = 14.0
    assert float(filas[-1]["media_temp_max_7d"]) == 14.0
    # El séptimo día promedia 10..16 = 13.0
    assert float(filas[6]["media_temp_max_7d"]) == 13.0


def test_informe_con_join_y_agregacion(conn):
    db.upsert_municipios(conn, [MUNICIPIO])
    db.upsert_predicciones(
        conn,
        [prediccion(date(2026, 12, 6), 10), prediccion(date(2026, 12, 7), 20)],
    )
    conn.commit()

    markdown = report.build_markdown(conn, today=date(2026, 12, 1))

    assert "Madrid" in markdown
    assert "15.0" in markdown  # media de 10 y 20
    assert "v_media_7dias" in markdown
