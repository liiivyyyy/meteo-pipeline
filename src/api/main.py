"""FastAPI de solo lectura: /municipios y /prediccion/{municipio_id}."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from src.api.snapshot_store import SnapshotStore, SnapshotUnavailable
from src.models import Municipio, PrediccionDia, Snapshot
from src.settings import get_aemet_api_key

API_VERSION = "0.1.0"
STATIC_DIR = Path(__file__).resolve().parent / "static"
INDEX_HTML = (STATIC_DIR / "index.html").read_text(encoding="utf-8")


class MunicipiosResponse(BaseModel):
    generado_en: datetime
    fuente: str
    municipios: list[Municipio]


class DiaOut(BaseModel):
    fecha: date
    temp_max: float | None
    temp_min: float | None
    prob_precipitacion: int | None
    humedad_media: int | None
    viento_kmh: float | None
    descripcion: str | None


class PrediccionResponse(BaseModel):
    generado_en: datetime
    fuente: str
    municipio: Municipio
    dias: list[DiaOut]


def _dia_out(prediccion: PrediccionDia) -> DiaOut:
    return DiaOut(
        fecha=prediccion.fecha,
        temp_max=prediccion.temp_max,
        temp_min=prediccion.temp_min,
        prob_precipitacion=prediccion.prob_precipitacion,
        humedad_media=prediccion.humedad_media,
        viento_kmh=prediccion.viento_kmh,
        descripcion=prediccion.descripcion,
    )


def _buscar_municipio(snapshot: Snapshot, municipio_id: str) -> Municipio | None:
    return next((m for m in snapshot.municipios if m.id == municipio_id), None)


def create_app(*, store: SnapshotStore | None = None) -> FastAPI:
    app = FastAPI(
        title="meteo-pipeline API",
        version=API_VERSION,
        description=(
            "API de solo lectura sobre el snapshot diario de predicciones. "
            "Los datos provienen de AEMET OpenData (o Open-Meteo como alternativa).\n\n"
            "**Panel visual:** [abrir dashboard](/) · "
            "**Contrato OpenAPI:** [openapi.json](/openapi.json)"
        ),
    )
    snapshot_store = store or SnapshotStore()

    @app.exception_handler(SnapshotUnavailable)
    async def _snapshot_unavailable(_request, exc: SnapshotUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.get("/", include_in_schema=False)
    def root() -> HTMLResponse:
        """Panel visual (HTML) que consume los mismos endpoints JSON."""
        return HTMLResponse(INDEX_HTML)

    @app.get("/health", tags=["ops"])
    def health() -> dict:
        info: dict = {"status": "ok", "snapshot": {"loaded": False}, "aemet_key": False}
        try:
            snapshot = snapshot_store.get()
            info["snapshot"] = {
                "loaded": True,
                "generated_at": snapshot.generated_at.isoformat(),
                "source": snapshot.source,
            }
        except SnapshotUnavailable:
            info["status"] = "degraded"
        except Exception as exc:  # noqa: BLE001 - /health nunca debe caerse
            info["status"] = "degraded"
            info["snapshot"] = {"loaded": False, "error": str(exc)}

        try:
            info["aemet_key"] = get_aemet_api_key() is not None
        except Exception:  # noqa: BLE001 - SSM puede no estar configurado en local
            info["aemet_key"] = False
        return info

    @app.get("/municipios", response_model=MunicipiosResponse, tags=["meteo"])
    def municipios() -> MunicipiosResponse:
        """Lista los municipios cargados en el último snapshot."""
        snapshot = snapshot_store.get()
        return MunicipiosResponse(
            generado_en=snapshot.generated_at,
            fuente=snapshot.source,
            municipios=snapshot.municipios,
        )

    @app.get(
        "/prediccion/{municipio_id}",
        response_model=PrediccionResponse,
        responses={404: {"description": "Municipio no encontrado en el snapshot"}},
        tags=["meteo"],
    )
    def prediccion(municipio_id: str) -> PrediccionResponse:
        """Predicción de los próximos 7 días para un municipio."""
        snapshot = snapshot_store.get()
        municipio = _buscar_municipio(snapshot, municipio_id)
        if municipio is None:
            raise HTTPException(
                status_code=404,
                detail=f"Municipio '{municipio_id}' no encontrado en el snapshot",
            )

        dias = sorted(
            (p for p in snapshot.predicciones if p.municipio_id == municipio_id),
            key=lambda p: p.fecha,
        )[:7]
        return PrediccionResponse(
            generado_en=snapshot.generated_at,
            fuente=snapshot.source,
            municipio=municipio,
            dias=[_dia_out(dia) for dia in dias],
        )

    return app


app = create_app()
