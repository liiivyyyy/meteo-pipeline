"""Modelos de dominio compartidos por ingesta, base de datos y API."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Municipio(BaseModel):
    """Municipio soportado por el pipeline (código INE de 5 dígitos)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^\d{5}$", description="Código INE de 5 dígitos")
    nombre: str = Field(min_length=1, max_length=120)
    provincia: str = Field(min_length=1, max_length=120)


class PrediccionDia(BaseModel):
    """Predicción normalizada para un municipio y un día."""

    model_config = ConfigDict(extra="forbid")

    municipio_id: str = Field(pattern=r"^\d{5}$")
    fecha: date
    temp_max: float | None = Field(default=None, ge=-60, le=60)
    temp_min: float | None = Field(default=None, ge=-60, le=60)
    prob_precipitacion: int | None = Field(default=None, ge=0, le=100)
    humedad_media: int | None = Field(default=None, ge=0, le=100)
    viento_kmh: float | None = Field(default=None, ge=0, le=400)
    descripcion: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _temp_max_ge_min(self) -> PrediccionDia:
        if (
            self.temp_max is not None
            and self.temp_min is not None
            and self.temp_max < self.temp_min
        ):
            raise ValueError(
                f"temp_max ({self.temp_max}) no puede ser menor que temp_min ({self.temp_min})"
                f" para {self.municipio_id} el {self.fecha.isoformat()}"
            )
        return self


class Snapshot(BaseModel):
    """Contrato del snapshot que se publica en S3 y sirve la API."""

    generated_at: datetime
    source: str = Field(min_length=1, max_length=40)
    municipios: list[Municipio]
    predicciones: list[PrediccionDia]
