"""Municipios externos al snapshot: geocodificación y predicción en vivo.

El snapshot diario solo contiene los municipios del pipeline. Para que el panel
permita añadir cualquier otro municipio, se usa el geocodificador público de
Open-Meteo (sin clave) y su API de predicción por coordenadas. El resultado se
sirve con el mismo formato que `/prediccion/{id}`, pero se marca como ``en vivo``
porque no procede del snapshot ni de PostgreSQL.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from src.http import HttpError, get_json
from src.weather_codes import describe_weather_code

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
EXTERNAL_ID_PREFIX = "ext-"
MAX_RESULTS = 8
REQUEST_TIMEOUT = 10


class ExternalApiError(RuntimeError):
    """Open-Meteo no devolvió una respuesta utilizable."""


class MunicipioExterno(BaseModel):
    """Municipio que no forma parte del snapshot del pipeline."""

    id: str = Field(min_length=1, max_length=64)
    nombre: str = Field(min_length=1, max_length=120)
    provincia: str = Field(default="", max_length=160)
    pais: str = Field(default="", max_length=120)
    latitud: float = Field(ge=-90, le=90)
    longitud: float = Field(ge=-180, le=180)


def _texto(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _provincia(item: dict[str, Any]) -> str:
    admin2 = _texto(item.get("admin2"))
    admin1 = _texto(item.get("admin1"))
    if admin2 and admin1 and admin2.lower() != admin1.lower():
        return f"{admin2}, {admin1}"
    return admin2 or admin1 or _texto(item.get("country"))


def _pais(item: dict[str, Any]) -> str:
    if item.get("country_code") == "ES":
        return "España"
    return _texto(item.get("country"))


def _external_id(item: dict[str, Any], latitud: float, longitud: float) -> str:
    raw = item.get("id")
    if raw not in (None, ""):
        return f"{EXTERNAL_ID_PREFIX}{raw}"
    return f"{EXTERNAL_ID_PREFIX}{latitud:.4f},{longitud:.4f}"


def _municipio(item: object) -> MunicipioExterno | None:
    if not isinstance(item, dict):
        return None

    nombre = _texto(item.get("name"))
    latitud = item.get("latitude")
    longitud = item.get("longitude")
    if (
        not nombre
        or not isinstance(latitud, (int, float))
        or not isinstance(longitud, (int, float))
    ):
        return None
    if not (-90 <= latitud <= 90 and -180 <= longitud <= 180):
        return None

    return MunicipioExterno(
        id=_external_id(item, float(latitud), float(longitud)),
        nombre=nombre,
        provincia=_provincia(item),
        pais=_pais(item),
        latitud=float(latitud),
        longitud=float(longitud),
    )


def buscar_municipios(q: str, *, count: int = MAX_RESULTS) -> list[MunicipioExterno]:
    """Busca municipios por nombre en el geocodificador de Open-Meteo."""
    try:
        payload = get_json(
            GEOCODING_URL,
            params={"name": q, "count": count, "language": "es", "format": "json"},
            timeout=REQUEST_TIMEOUT,
            retries=1,
            backoff=0.3,
        )
    except HttpError as exc:
        raise ExternalApiError(str(exc)) from exc

    if not isinstance(payload, dict):
        raise ExternalApiError("Respuesta de geocodificación no reconocida")

    items = payload.get("results")
    if not isinstance(items, list):
        return []

    # España primero y, dentro de cada país, los núcleos más poblados.
    def orden(item: object) -> tuple[int, int]:
        if not isinstance(item, dict):
            return (2, 0)
        return (
            0 if item.get("country_code") == "ES" else 1,
            -int(item.get("population") or 0),
        )

    resultados: list[MunicipioExterno] = []
    vistos: set[str] = set()
    for item in sorted(items, key=orden):
        municipio = _municipio(item)
        if municipio is None or municipio.id in vistos:
            continue
        vistos.add(municipio.id)
        resultados.append(municipio)
        if len(resultados) >= count:
            break
    return resultados


def _at(values: object, index: int) -> object | None:
    if isinstance(values, list) and index < len(values):
        return values[index]
    return None


def _probabilidad(value: object) -> int | None:
    if value is None:
        return None
    try:
        return max(0, min(100, int(round(float(value)))))
    except (TypeError, ValueError):
        return None


def prediccion_externa(latitud: float, longitud: float) -> list[dict[str, Any]]:
    """Predicción a 7 días para unas coordenadas, con Open-Meteo."""
    try:
        payload = get_json(
            FORECAST_URL,
            params={
                "latitude": latitud,
                "longitude": longitud,
                "daily": (
                    "temperature_2m_max,temperature_2m_min,"
                    "precipitation_probability_max,wind_speed_10m_max,weather_code"
                ),
                "timezone": "Europe/Madrid",
                "forecast_days": 7,
            },
            timeout=REQUEST_TIMEOUT,
            retries=1,
            backoff=0.3,
        )
    except HttpError as exc:
        raise ExternalApiError(str(exc)) from exc

    if not isinstance(payload, dict):
        raise ExternalApiError("Respuesta de predicción no reconocida")

    daily = payload.get("daily")
    if not isinstance(daily, dict):
        raise ExternalApiError("Open-Meteo no devolvió 'daily'")

    fechas = daily.get("time")
    if not isinstance(fechas, list) or not fechas:
        raise ExternalApiError("Open-Meteo no devolvió fechas")

    dias: list[dict[str, Any]] = []
    for index, fecha in enumerate(fechas):
        code = _at(daily.get("weather_code"), index)
        dias.append(
            {
                "fecha": str(fecha),
                "temp_max": _at(daily.get("temperature_2m_max"), index),
                "temp_min": _at(daily.get("temperature_2m_min"), index),
                "prob_precipitacion": _probabilidad(
                    _at(daily.get("precipitation_probability_max"), index)
                ),
                "humedad_media": None,
                "viento_kmh": _at(daily.get("wind_speed_10m_max"), index),
                "descripcion": describe_weather_code(
                    int(code) if isinstance(code, (int, float)) else None
                ),
            }
        )
    return dias
