"""Informe diario en Markdown generado con SQL (JOIN + agregación + vista)."""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from src import db


def build_markdown(conn, *, today: date | None = None) -> str:
    today = today or datetime.now(UTC).date()

    resumen = conn.execute(
        """
        SELECT m.id,
               m.nombre,
               m.provincia,
               count(*) AS dias,
               round(avg(p.temp_max)::numeric, 1) AS temp_max_media,
               round(avg(p.temp_min)::numeric, 1) AS temp_min_media,
               round(avg(p.prob_precipitacion)::numeric, 0) AS prob_precipitacion_media
          FROM municipios m
          JOIN predicciones p ON p.municipio_id = m.id
         WHERE p.fecha >= %s
         GROUP BY m.id, m.nombre, m.provincia
         ORDER BY m.nombre
        """,
        (today,),
    ).fetchall()

    lineas = [
        f"## Predicción media desde {today.isoformat()}",
        "",
        "| Municipio | Provincia | Días | Máx. media | Mín. media | Prob. precip. media |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for fila in resumen:
        lineas.append(
            "| {nombre} | {provincia} | {dias} | {temp_max_media} °C | "
            "{temp_min_media} °C | {prob_precipitacion_media} % |".format(**fila)
        )

    if resumen:
        primero = resumen[0]
        ventana = conn.execute(
            """
            SELECT fecha,
                   round(media_temp_max_7d::numeric, 1) AS media_temp_max_7d,
                   round(media_temp_min_7d::numeric, 1) AS media_temp_min_7d
              FROM v_media_7dias
             WHERE municipio_id = %s
             ORDER BY fecha
             LIMIT 3
            """,
            (primero["id"],),
        ).fetchall()
        if ventana:
            lineas += [
                "",
                f"Ventana móvil de 7 días (`v_media_7dias`, {primero['nombre']}):",
                "",
                "| Fecha | Media máx. 7d | Media mín. 7d |",
                "|---|---:|---:|",
            ]
            for fila in ventana:
                lineas.append(
                    f"| {fila['fecha']} | {fila['media_temp_max_7d']} °C | "
                    f"{fila['media_temp_min_7d']} °C |"
                )

    lineas += [
        "",
        f"_Generado a las {datetime.now(UTC).isoformat(timespec='seconds')} UTC._",
    ]
    return "\n".join(lineas) + "\n"


def write_report(conn, out_dir: str | Path = "reports", *, today: date | None = None) -> Path:
    today = today or datetime.now(UTC).date()
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{today.isoformat()}.md"
    path.write_text(build_markdown(conn, today=today), encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    import os

    parser = argparse.ArgumentParser(description="Genera el informe diario desde PostgreSQL")
    parser.add_argument("--dsn", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--out-dir", default="reports")
    args = parser.parse_args(argv)

    if not args.dsn:
        print("Falta DATABASE_URL o --dsn", file=sys.stderr)
        return 2

    with db.connect(args.dsn) as conn:
        path = write_report(conn, args.out_dir)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
