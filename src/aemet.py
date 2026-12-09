"""Cliente de AEMET OpenData y normalización de su respuesta."""

from __future__ import annotations

import time
from typing import Any

import requests

from src.http import DEFAULT_BACKOFF, DEFAULT_RETRIES, DEFAULT_TIMEOUT, get_json
from src.models import PrediccionDia

BASE_URL = "https://opendata.aemet.es/opendata/api"
DIARIA_URL = BASE_URL + "/prediccion/especifica/municipio/diaria/{municipio_id}"
MUNICIPIOS_URL = BASE_URL + "/maestro/municipios"
MUNICIPIO_PAUSE_SECONDS = 0.6  # AEMET limita a ~50 peticiones/minuto


class AemetError(RuntimeError):
    """Respuesta de AEMET inválida o no disponible."""


class AemetClient:
    def __init__(
        self,
        api_key: str,
        *,
        session=None,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = DEFAULT_RETRIES,
        backoff: float = DEFAULT_BACKOFF,
        pause: float = MUNICIPIO_PAUSE_SECONDS,
        sleep=time.sleep,
    ) -> None:
        if not api_key:
            raise AemetError("Falta la clave de AEMET (AEMET_API_KEY o parámetro SSM)")
        self.api_key = api_key
        self.session = session or requests.Session()
        self.timeout = timeout
        self.retries = retries
        self.backoff = backoff
        self.pause = pause
        self.sleep = sleep

    def _get(self, url: str) -> Any:
        return get_json(
            url,
            session=self.session,
            headers={"api_key": self.api_key, "Accept": "application/json"},
            timeout=self.timeout,
            retries=self.retries,
            backoff=self.backoff,
            sleep=self.sleep,
        )

    def fetch_raw(self, municipio_id: str) -> Any:
        """Descarga la predicción diaria de un municipio.

        AEMET usa un patrón de dos saltos: el primer endpoint devuelve una URL
        temporal (`datos`) que hay que volver a pedir. Esa URL a veces contiene
        un string con otra URL cuando el fichero aún no está listo.
        """
        envelope = self._get(DIARIA_URL.format(municipio_id=municipio_id))
        if not isinstance(envelope, dict):
            raise AemetError(f"Respuesta inesperada de AEMET para {municipio_id}: {envelope!r}")

        estado = envelope.get("estado")
        if estado != 200:
            raise AemetError(
                f"AEMET devolvió estado {estado!r} para {municipio_id}: "
                f"{envelope.get('descripcion', 'sin descripción')}"
            )

        datos_url = envelope.get("datos")
        if not isinstance(datos_url, str) or not datos_url.startswith("http"):
            raise AemetError(f"AEMET no devolvió una URL de datos válida para {municipio_id}")

        payload = self._get(datos_url)
        if isinstance(payload, str) and payload.startswith("http"):
            payload = self._get(payload)

        if self.pause:
            self.sleep(self.pause)
        return payload

    def fetch_prediccion(self, municipio_id: str) -> list[PrediccionDia]:
        return parse_prediccion(municipio_id, self.fetch_raw(municipio_id))

    def fetch_municipios(self) -> list[dict[str, Any]]:
        """Descarga el maestro de municipios de AEMET."""
        envelope = self._get(MUNICIPIOS_URL)
        if not isinstance(envelope, dict):
            raise AemetError(f"Respuesta inesperada del maestro de municipios: {envelope!r}")

        estado = envelope.get("estado")
        if estado != 200:
            raise AemetError(
                f"AEMET devolvió estado {estado!r} al listar municipios: "
                f"{envelope.get('descripcion', 'sin descripción')}"
            )

        datos_url = envelope.get("datos")
        if not isinstance(datos_url, str) or not datos_url.startswith("http"):
            raise AemetError("AEMET no devolvió una URL válida para el maestro de municipios")

        payload = self._get(datos_url)
        if isinstance(payload, str) and payload.startswith("http"):
            payload = self._get(payload)

        if not isinstance(payload, list):
            raise AemetError("El maestro de municipios de AEMET no devolvió una lista")
        return [item for item in payload if isinstance(item, dict)]


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    number = _to_float(value)
    return None if number is None else int(round(number))


def _mean(values: list[Any]) -> float | None:
    numbers = [n for n in (_to_float(v) for v in values) if n is not None]
    return sum(numbers) / len(numbers) if numbers else None


def _max_value(items: Any) -> float | None:
    if not isinstance(items, list):
        return None
    numbers = [n for n in (_to_float(item.get("value")) for item in items) if n is not None]
    return max(numbers) if numbers else None


def _parse_humidity(humedad: Any) -> int | None:
    if isinstance(humedad, dict):
        dato = humedad.get("dato")
        if isinstance(dato, list):
            value = _mean([item.get("valor") for item in dato if isinstance(item, dict)])
            if value is not None:
                return _to_int(value)
        maxima = _to_float(humedad.get("maxima"))
        minima = _to_float(humedad.get("minima"))
        if maxima is not None and minima is not None:
            return _to_int((maxima + minima) / 2)
        return _to_int(maxima if maxima is not None else minima)
    if isinstance(humedad, list):
        return _to_int(_mean([item.get("valor") for item in humedad if isinstance(item, dict)]))
    return None


def _parse_sky(estado_cielo: Any) -> str | None:
    if not isinstance(estado_cielo, list):
        return None
    entries = [item for item in estado_cielo if isinstance(item, dict)]
    preferred = next((item for item in entries if item.get("periodo") == "12-18"), None)
    for item in (preferred, *entries):
        if item and item.get("descripcion"):
            return str(item["descripcion"])[:200]
    return None


def parse_prediccion(municipio_id: str, payload: Any) -> list[PrediccionDia]:
    """Convierte la respuesta cruda de AEMET en filas normalizadas y validadas."""
    if isinstance(payload, dict):
        entries = [payload]
    elif isinstance(payload, list):
        entries = payload
    else:
        raise AemetError(f"Payload de AEMET no reconocido para {municipio_id}")

    if not entries or not isinstance(entries[0], dict):
        raise AemetError(f"Payload de AEMET vacío para {municipio_id}")

    dias = entries[0].get("prediccion", {}).get("dia")
    if not isinstance(dias, list) or not dias:
        raise AemetError(f"AEMET no devolvió días de predicción para {municipio_id}")

    resultados: list[PrediccionDia] = []
    for dia in dias:
        if not isinstance(dia, dict):
            continue
        fecha = str(dia.get("fecha", ""))[:10]
        if len(fecha) != 10:
            raise AemetError(f"Fecha no ISO en la respuesta de AEMET para {municipio_id}: {fecha!r}")

        temperatura = dia.get("temperatura") or {}
        viento = dia.get("viento") or []
        velocidad_max = None
        if isinstance(viento, list):
            velocidades = [
                _to_float(item.get("velocidad")) for item in viento if isinstance(item, dict)
            ]
            velocidades = [v for v in velocidades if v is not None]
            velocidad_max = max(velocidades) if velocidades else None

        resultados.append(
            PrediccionDia(
                municipio_id=municipio_id,
                fecha=fecha,
                temp_max=_to_float(temperatura.get("maxima")),
                temp_min=_to_float(temperatura.get("minima")),
                prob_precipitacion=_to_int(_max_value(dia.get("probPrecipitacion"))),
                humedad_media=_parse_humidity(dia.get("humedadRelativa")),
                viento_kmh=velocidad_max,
                descripcion=_parse_sky(dia.get("estadoCielo")),
            )
        )

    if not resultados:
        raise AemetError(f"No se pudo normalizar ningún día de AEMET para {municipio_id}")
    return resultados
