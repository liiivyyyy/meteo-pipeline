"""Municipios externos al snapshot: geocodificación y predicción en vivo.

El buscador es SOLO España. Fuente:
- AEMET (maestro de municipios) si hay clave API configurada.
- Open-Meteo geocoding (filtrado a ES) si no hay clave o AEMET falla.

La predicción de municipios externos se obtiene por coordenadas con Open-Meteo.
Se marca como "en vivo" porque no procede del snapshot ni de PostgreSQL.
"""

from __future__ import annotations

import re
import time
import unicodedata
from typing import Any

from pydantic import BaseModel, Field

from src.aemet import AemetClient
from src.http import HttpError, get_json
from src.settings import get_aemet_api_key
from src.weather_codes import describe_weather_code

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
EXTERNAL_ID_PREFIX = "ext-"
MAX_RESULTS = 8
REQUEST_TIMEOUT = 10
_MAESTRO_CACHE: dict[str, Any] = {"at": 0.0, "items": []}
_MAESTRO_TTL = 6 * 60 * 60  # 6 horas


class ExternalApiError(RuntimeError):
    """No se pudo obtener una respuesta utilizable."""


class MunicipioExterno(BaseModel):
    """Municipio que no forma parte del snapshot del pipeline."""

    id: str = Field(min_length=1, max_length=64)
    nombre: str = Field(min_length=1, max_length=120)
    provincia: str = Field(default="", max_length=160)
    pais: str = Field(default="España", max_length=120)
    latitud: float = Field(ge=-90, le=90)
    longitud: float = Field(ge=-180, le=180)


def _texto(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _norm(value: str) -> str:
    value = unicodedata.normalize("NFD", value or "")
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", value).strip().lower()


def _provincia_om(item: dict[str, Any]) -> str:
    admin2 = _texto(item.get("admin2"))
    admin1 = _texto(item.get("admin1"))
    if admin2 and admin1 and admin2.lower() != admin1.lower():
        return f"{admin2}, {admin1}"
    return admin2 or admin1 or "España"


def _municipio_om(item: object) -> MunicipioExterno | None:
    if not isinstance(item, dict):
        return None
    if item.get("country_code") != "ES":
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

    raw_id = item.get("id")
    mid = f"{EXTERNAL_ID_PREFIX}{raw_id}" if raw_id not in (None, "") else f"{EXTERNAL_ID_PREFIX}{latitud:.4f},{longitud:.4f}"
    return MunicipioExterno(
        id=mid,
        nombre=nombre,
        provincia=_provincia_om(item),
        pais="España",
        latitud=float(latitud),
        longitud=float(longitud),
    )


def _buscar_openmeteo(q: str, *, count: int = MAX_RESULTS) -> list[MunicipioExterno]:
    try:
        payload = get_json(
            GEOCODING_URL,
            params={"name": q, "count": max(count * 3, 20), "language": "es", "format": "json", "countryCode": "ES"},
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

    resultados: list[MunicipioExterno] = []
    vistos: set[str] = set()
    for item in sorted(items, key=lambda it: -int(it.get("population") or 0) if isinstance(it, dict) else 0):
        municipio = _municipio_om(item)
        if municipio is None or municipio.id in vistos:
            continue
        vistos.add(municipio.id)
        resultados.append(municipio)
        if len(resultados) >= count:
            break
    return resultados


def _aemet_maestro(api_key: str) -> list[dict[str, Any]]:
    now = time.time()
    if _MAESTRO_CACHE["items"] and now - _MAESTRO_CACHE["at"] < _MAESTRO_TTL:
        return _MAESTRO_CACHE["items"]
    client = AemetClient(api_key, timeout=REQUEST_TIMEOUT, retries=1, backoff=0.3, pause=0)
    items = client.fetch_municipios()
    _MAESTRO_CACHE["items"] = items
    _MAESTRO_CACHE["at"] = now
    return items


def _parse_latlon(value: object) -> float | None:
    # AEMET usa "41º23'05.24208\"" o decimal con coma.
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    # decimal
    try:
        return float(raw.replace(",", "."))
    except ValueError:
        pass
    m = re.match(r"^\s*(\d+)[º°]\s*(\d+)['’]\s*([\d.,]+)[\"”]?\s*([NSEWO])?\s*$", raw, re.IGNORECASE)
    if not m:
        return None
    deg, minutes, seconds, hemi = m.groups()
    val = float(deg) + float(minutes) / 60 + float(seconds.replace(",", ".")) / 3600
    if (hemi or "").upper() in ("S", "O", "W"):
        val = -val
    return val


def _nombre_aemet(item: dict[str, Any]) -> str:
    nombre = _texto(item.get("nombre"))
    # "Madrid, Madrid" -> "Madrid" (nombre, provincia) en algunos formatos? No: nombre suele ser solo municipio.
    # AEMET maestro: {"id":"id28079","nombre":"Madrid"} o con campo capital/nombre largo.
    # También puede venir "A Coruña" etc.
    nombre = re.sub(r"^id\d+\s+", "", nombre, flags=re.IGNORECASE).strip()
    return nombre


def _id_aemet(item: dict[str, Any]) -> str | None:
    raw = _texto(item.get("id") or item.get("id_old") or item.get("codigo"))
    if not raw:
        return None
    raw = raw.replace("id", "").strip()
    # códigos tipo "28079" o "28079" con prefijo provincia
    m = re.search(r"(\d{5})", raw)
    if m:
        return m.group(1)
    if raw.isdigit() and len(raw) >= 5:
        return raw[-5:]
    return None


def _provincia_aemet(item: dict[str, Any]) -> str:
    for key in ("provincia", "provinciaNombre", "nombreProvincia"):
        val = _texto(item.get(key))
        if val:
            return val
    # a veces viene en capital: "Madrid (Madrid)"
    cap = _texto(item.get("capital"))
    m = re.search(r"\(([^)]+)\)\s*$", cap)
    if m:
        return m.group(1).strip()
    return "España"


def _buscar_aemet(q: str, *, count: int = MAX_RESULTS, api_key: str) -> list[MunicipioExterno]:
    items = _aemet_maestro(api_key)
    nq = _norm(q)
    if not nq:
        return []

    scored: list[tuple[int, str, MunicipioExterno]] = []
    vistos: set[str] = set()
    for item in items:
        nombre = _nombre_aemet(item)
        if not nombre:
            continue
        nn = _norm(nombre)
        if nq not in nn:
            continue
        mid = _id_aemet(item)
        lat = _parse_latlon(item.get("latitud_dec") or item.get("latitud"))
        lon = _parse_latlon(item.get("longitud_dec") or item.get("longitud"))
        if mid is None or lat is None or lon is None:
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        # En AEMET la longitud oeste puede venir positiva en formato DMS; si es > 30 en ES, ajusta signo.
        # España peninsular/baleares/canarias: lon entre ~-18 y ~4.5
        if lon > 10:
            lon = -lon
        if mid in vistos:
            continue
        vistos.add(mid)
        # score: empieza por > contiene; más corto = más exacto
        score = 0 if nn.startswith(nq) else 1
        score = score * 100 + abs(len(nn) - len(nq))
        scored.append((score, nombre, MunicipioExterno(
            id=f"{EXTERNAL_ID_PREFIX}{mid}",
            nombre=nombre,
            provincia=_provincia_aemet(item),
            pais="España",
            latitud=lat,
            longitud=lon,
        )))

    scored.sort(key=lambda t: (t[0], t[1]))
    return [m for _, _, m in scored[:count]]


def buscar_municipios(q: str, *, count: int = MAX_RESULTS) -> list[MunicipioExterno]:
    """Busca municipios de España por nombre.

    Usa AEMET si hay clave; si no (o si falla), usa Open-Meteo filtrado a ES.
    """
    q = (q or "").strip()
    if len(q) < 2:
        return []

    api_key = None
    try:
        api_key = get_aemet_api_key()
    except Exception:
        api_key = None

    if api_key:
        try:
            return _buscar_aemet(q, count=count, api_key=api_key)
        except Exception:
            # Fallback transparente a Open-Meteo (solo España)
            pass

    return _buscar_openmeteo(q, count=count)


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
