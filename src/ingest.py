"""Orquestación de la ingesta: descarga, validación, PostgreSQL y snapshot."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from src import db, report, storage
from src.aemet import AemetClient
from src.models import Municipio, PrediccionDia, Snapshot
from src.municipios import MUNICIPIOS
from src.openmeteo import OpenMeteoClient
from src.settings import Settings, get_aemet_api_key, get_settings

logger = logging.getLogger("meteo.ingest")


class IngestConfigError(RuntimeError):
    """Configuración incompleta para ejecutar la ingesta."""


@dataclass(frozen=True)
class IngestResult:
    source: str
    municipios: int
    dias: int
    rows_written: int
    snapshot_path: str
    s3_key: str | None
    report_path: str | None
    status: str

    def as_dict(self) -> dict:
        return asdict(self)


def collect(
    source: str,
    *,
    api_key: str | None = None,
    session=None,
    sleep=time.sleep,
    pause: float | None = None,
    municipios: list[Municipio] | None = None,
) -> tuple[list[Municipio], list[PrediccionDia]]:
    """Descarga y valida la predicción de todos los municipios."""
    municipios = municipios or MUNICIPIOS
    dias: list[PrediccionDia] = []

    if source == "aemet":
        kwargs = {"sleep": sleep} if pause is None else {"sleep": sleep, "pause": pause}
        client = AemetClient(api_key or "", session=session, **kwargs)
        for municipio in municipios:
            dias.extend(client.fetch_prediccion(municipio.id))
    elif source == "open-meteo":
        kwargs = {"sleep": sleep} if pause is None else {"sleep": sleep, "pause": pause}
        client = OpenMeteoClient(session=session, **kwargs)
        for municipio in municipios:
            dias.extend(client.fetch_prediccion(municipio))
    else:
        raise IngestConfigError(
            f"Fuente desconocida: {source!r}. Usa 'aemet' u 'open-meteo'."
        )

    # Deduplicación defensiva: la garantía real es UNIQUE (municipio_id, fecha).
    unicos: dict[tuple[str, str], PrediccionDia] = {}
    for dia in dias:
        unicos[(dia.municipio_id, dia.fecha.isoformat())] = dia
    if len(unicos) != len(dias):
        logger.warning(
            "Se han descartado %d filas duplicadas en la respuesta", len(dias) - len(unicos)
        )

    ordenados = sorted(unicos.values(), key=lambda d: (d.municipio_id, d.fecha))
    return municipios, ordenados


def write_snapshot(snapshot: Snapshot, directory: str | Path) -> Path:
    """Escribe `snapshots/YYYY-MM-DD.json` en local."""
    path_dir = Path(directory)
    path_dir.mkdir(parents=True, exist_ok=True)
    path = path_dir / f"{snapshot.generated_at.date().isoformat()}.json"
    payload = snapshot.model_dump(mode="json")
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return path


def _snapshot_key(prefix: str, path: Path) -> str:
    normalized = prefix if prefix.endswith("/") else prefix + "/"
    return f"{normalized}{path.name}"


def _audit_failure(dsn: str | None, source: str, error: Exception) -> None:
    if not dsn:
        return
    try:
        with db.connect(dsn) as conn:
            ingesta_id = db.start_ingesta(conn, source)
            db.finish_ingesta(
                conn, ingesta_id, status="failed", rows_written=0, error=str(error)
            )
    except Exception:  # noqa: BLE001 - la auditoría nunca debe ocultar el error original
        logger.exception("No se pudo registrar el fallo en la tabla de auditoría")


def run(
    *,
    source: str | None = None,
    dsn: str | None = None,
    bucket: str | None = None,
    prefix: str | None = None,
    snapshot_dir: str | None = None,
    upload: bool = True,
    dry_run: bool = False,
    api_key: str | None = None,
    session=None,
    sleep=time.sleep,
    pause: float | None = None,
    municipios: list[Municipio] | None = None,
    settings: Settings | None = None,
) -> IngestResult:
    """Ejecuta una ingesta completa e idempotente."""
    settings = settings or get_settings()
    source = (source or settings.effective_source).lower()
    if source == "auto":
        source = "aemet" if (api_key or settings.aemet_api_key) else "open-meteo"
    dsn = dsn or settings.database_url
    bucket = bucket if bucket is not None else settings.snapshot_bucket
    prefix = prefix or settings.snapshot_prefix
    snapshot_dir = snapshot_dir or settings.snapshot_dir

    if dry_run and source == "aemet" and api_key is None:
        api_key = get_aemet_api_key(settings)

    logger.info("Ingesta source=%s dry_run=%s", source, dry_run)
    generated_at = datetime.now(UTC)
    municipios_usados = municipios or MUNICIPIOS

    try:
        municipios, dias = collect(
            source,
            api_key=api_key,
            session=session,
            sleep=sleep,
            pause=pause,
            municipios=municipios_usados,
        )
    except Exception as exc:
        logger.exception("Fallo al descargar o validar los datos")
        _audit_failure(dsn, source, exc)
        raise

    snapshot = Snapshot(
        generated_at=generated_at,
        source=source,
        municipios=municipios,
        predicciones=dias,
    )
    snapshot_path = write_snapshot(snapshot, snapshot_dir)
    key = _snapshot_key(prefix, snapshot_path)
    logger.info(
        "Snapshot local: %s (%d municipios, %d días)",
        snapshot_path,
        len(municipios),
        len(dias),
    )

    if dry_run:
        return IngestResult(
            source=source,
            municipios=len(municipios),
            dias=len(dias),
            rows_written=0,
            snapshot_path=str(snapshot_path),
            s3_key=None,
            report_path=None,
            status="dry-run",
        )

    if not dsn:
        raise IngestConfigError("Falta DATABASE_URL (o --dsn) para escribir en PostgreSQL")

    s3_key: str | None = None
    report_path: str | None = None
    rows_written = 0
    with db.connect(dsn) as conn:
        ingesta_id = db.start_ingesta(conn, source)
        try:
            with conn.transaction():
                db.upsert_municipios(conn, municipios)
                rows_written = db.upsert_predicciones(conn, dias)

            if bucket and upload:
                logger.info("Subiendo %s a s3://%s/%s", snapshot_path, bucket, key)
                storage.upload_file(
                    snapshot_path,
                    bucket,
                    key,
                    client=storage.s3_client(settings.aws_region),
                )
                s3_key = key

            db.finish_ingesta(
                conn,
                ingesta_id,
                status="success",
                rows_written=rows_written,
                snapshot_key=s3_key,
            )
        except Exception as exc:
            logger.exception("Fallo durante la escritura o la subida del snapshot")
            db.finish_ingesta(
                conn,
                ingesta_id,
                status="failed",
                rows_written=rows_written,
                error=str(exc),
            )
            raise

        try:
            report_path = str(report.write_report(conn))
        except Exception:  # noqa: BLE001 - el informe es auxiliar
            logger.exception("No se pudo generar el informe Markdown")

    logger.info(
        "Ingesta completada: %d filas, snapshot=%s, s3=%s",
        rows_written,
        snapshot_path,
        s3_key,
    )
    return IngestResult(
        source=source,
        municipios=len(municipios),
        dias=len(dias),
        rows_written=rows_written,
        snapshot_path=str(snapshot_path),
        s3_key=s3_key,
        report_path=report_path,
        status="success",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ingesta diaria de predicciones meteorológicas")
    parser.add_argument("--source", choices=["aemet", "open-meteo", "auto"], default=None)
    parser.add_argument("--dsn", default=None, help="DATABASE_URL (por defecto, variable de entorno)")
    parser.add_argument("--snapshot-dir", default=None)
    parser.add_argument("--no-upload", action="store_true", help="No subir el snapshot a S3")
    parser.add_argument("--dry-run", action="store_true", help="Descargar y validar sin escribir")
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = build_parser().parse_args(argv)
    try:
        result = run(
            source=args.source,
            dsn=args.dsn,
            snapshot_dir=args.snapshot_dir,
            upload=not args.no_upload,
            dry_run=args.dry_run,
        )
    except Exception as exc:  # noqa: BLE001 - el CLI traduce cualquier fallo a exit code 1
        logger.error("Ingesta fallida: %s", exc)
        return 1

    print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
