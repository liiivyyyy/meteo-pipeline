"""Cliente HTTP mínimo con timeout, reintentos y backoff exponencial."""

from __future__ import annotations

import random
import time
from typing import Any

import requests

DEFAULT_TIMEOUT = 20
DEFAULT_RETRIES = 3
DEFAULT_BACKOFF = 1.0


class HttpError(RuntimeError):
    """Fallo definitivo al llamar a una API externa."""


class NonRetryableHttpError(HttpError):
    """4xx que no tiene sentido reintentar (salvo 429)."""


class RetryableHttpError(HttpError):
    """5xx, 429 o respuesta no parseable."""


def get_json(
    url: str,
    *,
    session: requests.Session | None = None,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    backoff: float = DEFAULT_BACKOFF,
    sleep=time.sleep,
) -> Any:
    """Hace GET y devuelve JSON.

    Reintenta con espera creciente (backoff * 2**intento + jitter) ante
    errores de red, 429, 5xx y cuerpos que no son JSON. Un 4xx distinto de
    429 se propaga sin reintentar.
    """
    session = session or requests.Session()
    last_error: Exception | None = None

    for attempt in range(retries + 1):
        try:
            response = session.get(url, headers=headers, params=params, timeout=timeout)
            status = response.status_code
            if status == 429 or 500 <= status < 600:
                raise RetryableHttpError(f"HTTP {status} en {url}")
            if status >= 400:
                raise NonRetryableHttpError(f"HTTP {status} en {url}")
            response.encoding = "utf-8"
            return response.json()
        except NonRetryableHttpError:
            raise
        except (requests.RequestException, RetryableHttpError, ValueError) as exc:
            last_error = exc
            if attempt >= retries:
                break
            delay = backoff * (2**attempt) + random.uniform(0, 0.2 * backoff)
            sleep(delay)

    raise HttpError(f"GET {url} falló tras {retries + 1} intentos: {last_error}") from last_error
