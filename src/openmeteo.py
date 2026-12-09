"""Cliente de Open-Meteo (sin clave) usado como alternativa a AEMET."""

from __future__ import annotations

import time

import requests

from src.http import DEFAULT_BACKOFF, DEFAULT_RETRIES, DEFAULT_TIMEOUT, get_json
from src.models import Municipio, PrediccionDia
from src.municipios import COORDENADAS
from src.weather_codes import describe_weather_code

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
MUNICIPIO_PAUSE_SECONDS = 0.25


class OpenMeteoError(RuntimeError):
    """Respuesta inválida de Open-Meteo."""


class OpenMeteoClient:
    def __init__(
        self,
        *,
        session=None,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = DEFAULT_RETRIES,
        backoff: float = DEFAULT_BACKOFF,
        pause: float = MUNICIPIO_PAUSE_SECONDS,
        sleep=time.sleep,
    ) -> None:
        self.session = session or requests.Session()
        self.timeout = timeout
        self.retries = retries
        self.backoff = backoff
        self.pause = pause
        self.sleep = sleep

    def fetch_prediccion(self, municipio: Municipio) -> list[PrediccionDia]:
        try:
            latitude, longitude = COORDENADAS[municipio.id]
        except KeyError as exc:
            raise OpenMeteoError(f"Sin coordenadas para {municipio.id}") from exc

        payload = get_json(
            FORECAST_URL,
            session=self.session,
            params={
                "latitude": latitude,
                "longitude": longitude,
                "daily": (
                    "temperature_2m_max,temperature_2m_min,"
                    "precipitation_probability_max,wind_speed_10m_max,weather_code"
                ),
                "timezone": "Europe/Madrid",
                "forecast_days": 7,
            },
            timeout=self.timeout,
            retries=self.retries,
            backoff=self.backoff,
            sleep=self.sleep,
        )
        if self.pause:
            self.sleep(self.pause)
        return parse_prediccion(municipio.id, payload)


def _at(values: list, index: int):
    return values[index] if isinstance(values, list) and index < len(values) else None


def parse_prediccion(municipio_id: str, payload: object) -> list[PrediccionDia]:
    if not isinstance(payload, dict):
        raise OpenMeteoError(f"Payload de Open-Meteo no reconocido para {municipio_id}")

    daily = payload.get("daily")
    if not isinstance(daily, dict):
        raise OpenMeteoError(f"Open-Meteo no devolvió 'daily' para {municipio_id}")

    fechas = daily.get("time")
    if not isinstance(fechas, list) or not fechas:
        raise OpenMeteoError(f"Open-Meteo no devolvió fechas para {municipio_id}")

    resultados: list[PrediccionDia] = []
    for index, fecha in enumerate(fechas):
        code = _at(daily.get("weather_code"), index)
        resultados.append(
            PrediccionDia(
                municipio_id=municipio_id,
                fecha=str(fecha),
                temp_max=_at(daily.get("temperature_2m_max"), index),
                temp_min=_at(daily.get("temperature_2m_min"), index),
                prob_precipitacion=_at(daily.get("precipitation_probability_max"), index),
                humedad_media=None,
                viento_kmh=_at(daily.get("wind_speed_10m_max"), index),
                descripcion=describe_weather_code(int(code) if code is not None else None),
            )
        )
    return resultados
