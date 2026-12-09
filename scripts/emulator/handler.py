"""Handler mínimo para ejecutar la API en AWS Emulator.

El runtime Python de AWS Emulator usa RustPython y no puede importar las
extensiones nativas de las que dependen FastAPI/Pydantic. En AWS real se usa
`src.api.lambda_handler.handler`; este handler sirve el mismo contrato JSON y
el panel HTML leyendo el snapshot de S3, con solo la biblioteca estándar y
`boto3` (que el emulador proporciona al guest).

No se despliega en AWS: `scripts/build_lambda.sh` sigue siendo el empaquetado
de producción.
"""

import json
import os
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime

CACHE_TTL_SECONDS = 60
_CACHE = {"at": 0.0, "key": None, "snapshot": None}
_HTML = {"body": None}
_AEMET_MAESTRO = {"at": 0.0, "items": []}
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
AEMET_MAESTRO_URL = "https://opendata.aemet.es/opendata/api/maestro/municipios"
WMO = {
    0: "Despejado", 1: "Mayormente despejado", 2: "Parcialmente nuboso", 3: "Nublado",
    45: "Niebla", 48: "Niebla con escarcha", 51: "Llovizna ligera", 53: "Llovizna moderada",
    55: "Llovizna densa", 61: "Lluvia ligera", 63: "Lluvia moderada", 65: "Lluvia fuerte",
    71: "Nieve ligera", 73: "Nieve moderada", 75: "Nieve fuerte", 80: "Chubascos ligeros",
    81: "Chubascos moderados", 82: "Chubascos violentos", 95: "Tormenta",
    96: "Tormenta con granizo", 99: "Tormenta fuerte con granizo",
}


def _json_response(status, payload):
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(payload, ensure_ascii=False),
    }


def _html_response(status, body):
    return {
        "statusCode": status,
        "headers": {"content-type": "text/html; charset=utf-8"},
        "body": body,
    }


def _index_html():
    """Lee el panel incluido en el ZIP (mismo fichero que sirve FastAPI)."""
    if _HTML["body"] is None:
        path = os.path.join(os.path.dirname(__file__), "static", "index.html")
        with open(path, encoding="utf-8") as handle:
            _HTML["body"] = handle.read()
    return _HTML["body"]


def _load_snapshot():
    now = time.time()
    if _CACHE["snapshot"] is not None and now - _CACHE["at"] < CACHE_TTL_SECONDS:
        return _CACHE["snapshot"]

    bucket = os.environ.get("SNAPSHOT_BUCKET")
    prefix = os.environ.get("SNAPSHOT_PREFIX", "snapshots/")
    if not bucket:
        raise RuntimeError("SNAPSHOT_BUCKET no está configurado")

    import boto3

    client = boto3.client("s3")
    listed = client.list_objects_v2(Bucket=bucket, Prefix=prefix)
    keys = sorted(
        item["Key"]
        for item in listed.get("Contents", [])
        if item["Key"].endswith(".json")
    )
    if not keys:
        raise RuntimeError(f"No hay snapshots en s3://{bucket}/{prefix}")

    key = keys[-1]
    body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
    snapshot = json.loads(body.decode("utf-8"))
    _CACHE.update({"at": now, "key": key, "snapshot": snapshot})
    return snapshot


def _aemet_key_configured():
    if os.environ.get("AEMET_API_KEY"):
        return True
    param = os.environ.get("AEMET_PARAM_NAME")
    if not param:
        return False
    try:
        import boto3

        client = boto3.client("ssm")
        client.get_parameter(Name=param, WithDecryption=True)
        return True
    except Exception:
        return False


def _municipio(snapshot, municipio_id):
    for item in snapshot.get("municipios", []):
        if item.get("id") == municipio_id:
            return item
    return None


def _dia(prediccion):
    return {
        "fecha": prediccion.get("fecha"),
        "temp_max": prediccion.get("temp_max"),
        "temp_min": prediccion.get("temp_min"),
        "prob_precipitacion": prediccion.get("prob_precipitacion"),
        "humedad_media": prediccion.get("humedad_media"),
        "viento_kmh": prediccion.get("viento_kmh"),
        "descripcion": prediccion.get("descripcion"),
    }


def _http_json(url, params=None, headers=None):
    params = params or {}
    query = urllib.parse.urlencode(params)
    full = url if not query else (url + ("&" if "?" in url else "?") + query)
    req = urllib.request.Request(
        full,
        headers={"User-Agent": "meteo-pipeline-emulator/1.0", "Accept": "application/json", **(headers or {})},
    )
    # El emulador puede inyectar proxies; las llamadas externas deben ir a
    # Internet, no al endpoint del emulador.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def _norm(value):
    import re as _re
    import unicodedata

    value = unicodedata.normalize("NFD", value or "")
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Mn")
    return _re.sub(r"\s+", " ", value).strip().lower()


def _parse_latlon(value):
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        return float(raw.replace(",", "."))
    except ValueError:
        pass
    import re as _re
    m = _re.match(r"^\s*(\d+)[º°]\s*(\d+)['’]\s*([\d.,]+)[\"”]?\s*([NSEWO])?\s*$", raw, _re.IGNORECASE)
    if not m:
        return None
    deg, minutes, seconds, hemi = m.groups()
    val = float(deg) + float(minutes) / 60 + float(seconds.replace(",", ".")) / 3600
    if (hemi or "").upper() in ("S", "O", "W"):
        val = -val
    return val


def _aemet_key():
    key = (os.environ.get("AEMET_API_KEY") or "").strip()
    if key:
        return key
    param = os.environ.get("AEMET_PARAM_NAME")
    if not param:
        return None
    try:
        import boto3
        client = boto3.client("ssm")
        resp = client.get_parameter(Name=param, WithDecryption=True)
        return resp["Parameter"]["Value"]
    except Exception:
        return None


def _buscar_aemet(q, api_key):
    now = time.time()
    if not _AEMET_MAESTRO["items"] or now - _AEMET_MAESTRO["at"] > 6 * 3600:
        envelope = _http_json(AEMET_MAESTRO_URL, {}, headers={"api_key": api_key, "Accept": "application/json"})
        if not isinstance(envelope, dict) or envelope.get("estado") != 200:
            raise RuntimeError(f"AEMET estado={envelope.get('estado') if isinstance(envelope, dict) else envelope!r}")
        datos_url = envelope.get("datos")
        if not isinstance(datos_url, str) or not datos_url.startswith("http"):
            raise RuntimeError("AEMET no devolvió URL de datos")
        payload = _http_json(datos_url, {})
        if not isinstance(payload, list):
            raise RuntimeError("maestro AEMET no es lista")
        _AEMET_MAESTRO["items"] = [x for x in payload if isinstance(x, dict)]
        _AEMET_MAESTRO["at"] = now

    nq = _norm(q)
    scored = []
    vistos = set()
    for item in _AEMET_MAESTRO["items"]:
        nombre = str(item.get("nombre") or "").strip()
        if not nombre:
            continue
        nn = _norm(nombre)
        if nq not in nn:
            continue
        raw_id = str(item.get("id") or "").replace("id", "").strip()
        import re as _re
        m = _re.search(r"(\d{5})", raw_id)
        mid = m.group(1) if m else (raw_id[-5:] if raw_id.isdigit() and len(raw_id) >= 5 else None)
        lat = _parse_latlon(item.get("latitud_dec") or item.get("latitud"))
        lon = _parse_latlon(item.get("longitud_dec") or item.get("longitud"))
        if not mid or lat is None or lon is None or mid in vistos:
            continue
        if lon > 10:
            lon = -lon
        vistos.add(mid)
        score = (0 if nn.startswith(nq) else 1) * 100 + abs(len(nn) - len(nq))
        scored.append((score, nombre, {
            "id": f"ext-{mid}",
            "nombre": nombre,
            "provincia": str(item.get("provincia") or "España"),
            "pais": "España",
            "latitud": lat,
            "longitud": lon,
        }))
    scored.sort(key=lambda t: (t[0], t[1]))
    return [m for _, _, m in scored[:8]]


def _buscar_openmeteo(q):
    payload = _http_json(
        GEOCODING_URL,
        {"name": q, "count": 12, "language": "es", "format": "json", "countryCode": "ES"},
    )
    resultados = []
    items = payload.get("results") or []
    items = sorted(items, key=lambda it: -(it.get("population") or 0) if isinstance(it, dict) else 0)
    for item in items:
        if item.get("country_code") != "ES":
            continue
        nombre = str(item.get("name") or "").strip()
        lat = item.get("latitude")
        lon = item.get("longitude")
        if not nombre or not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            continue
        admin2 = str(item.get("admin2") or "").strip()
        admin1 = str(item.get("admin1") or "").strip()
        provincia = f"{admin2}, {admin1}" if admin2 and admin1 and admin2.lower() != admin1.lower() else (admin2 or admin1 or "España")
        resultados.append({
            "id": f"ext-{item.get('id', f'{lat:.4f},{lon:.4f}')}",
            "nombre": nombre, "provincia": provincia, "pais": "España",
            "latitud": float(lat), "longitud": float(lon),
        })
        if len(resultados) >= 8:
            break
    return resultados


def _buscar(q):
    # Solo España. AEMET si hay clave; si no/falla, Open-Meteo (countryCode=ES).
    api_key = _aemet_key()
    if api_key:
        try:
            return _json_response(200, {"resultados": _buscar_aemet(q, api_key)})
        except Exception:
            pass
    try:
        return _json_response(200, {"resultados": _buscar_openmeteo(q)})
    except Exception as exc:
        return _json_response(502, {"detail": f"No se pudo buscar el municipio: {exc}"})


def _prediccion_externa(query):
    try:
        lat = float(query.get("lat", "nan"))
        lon = float(query.get("lon", "nan"))
    except ValueError:
        return _json_response(422, {"detail": "Coordenadas no válidas"})
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return _json_response(422, {"detail": "Coordenadas fuera de rango"})
    nombre = str(query.get("nombre") or "Municipio").strip() or "Municipio"
    try:
        payload = _http_json(
            FORECAST_URL,
            {
                "latitude": lat,
                "longitude": lon,
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max,weather_code",
                "timezone": "Europe/Madrid",
                "forecast_days": 7,
            },
        )
    except Exception as exc:
        return _json_response(502, {"detail": f"No se pudo consultar Open-Meteo: {exc}"})

    daily = payload.get("daily") or {}
    fechas = daily.get("time") or []
    dias = []
    for i, fecha in enumerate(fechas):
        code = (daily.get("weather_code") or [None])[i] if i < len(daily.get("weather_code") or []) else None
        prob_raw = (
            (daily.get("precipitation_probability_max") or [None])[i]
            if i < len(daily.get("precipitation_probability_max") or [])
            else None
        )
        prob = (
            max(0, min(100, int(round(float(prob_raw)))))
            if isinstance(prob_raw, (int, float))
            else None
        )
        dias.append(
            {
                "fecha": fecha,
                "temp_max": (daily.get("temperature_2m_max") or [None])[i] if i < len(daily.get("temperature_2m_max") or []) else None,
                "temp_min": (daily.get("temperature_2m_min") or [None])[i] if i < len(daily.get("temperature_2m_min") or []) else None,
                "prob_precipitacion": prob,
                "humedad_media": None,
                "viento_kmh": (daily.get("wind_speed_10m_max") or [None])[i] if i < len(daily.get("wind_speed_10m_max") or []) else None,
                "descripcion": WMO.get(int(code)) if isinstance(code, (int, float)) else None,
            }
        )
    return _json_response(
        200,
        {
            "generado_en": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "fuente": "open-meteo (en vivo)",
            "municipio": {
                "id": str(query.get("id") or f"ext-{lat:.4f},{lon:.4f}"),
                "nombre": nombre,
                "provincia": str(query.get("provincia") or ""),
                "pais": str(query.get("pais") or ""),
                "latitud": lat,
                "longitud": lon,
            },
            "dias": dias,
        },
    )


def _path_of(event):
    raw = event.get("rawPath") or event.get("path") or "/"
    if "requestContext" in event and "http" in event["requestContext"]:
        raw = event["requestContext"]["http"].get("path", raw)
    path = urllib.parse.unquote(raw.split("?")[0])
    # AWS Emulator publica la Function URL bajo /_aws/lambda-url/<id>/...
    marker = "/_aws/lambda-url/"
    if marker in path:
        remainder = path.split(marker, 1)[1]
        path = "/" + remainder.split("/", 1)[1] if "/" in remainder else "/"
    while "//" in path:
        path = path.replace("//", "/")
    return path


def _query_of(event):
    raw = event.get("rawQueryString")
    if isinstance(raw, str) and raw:
        return {k: v[-1] for k, v in urllib.parse.parse_qs(raw).items()}
    qs = event.get("queryStringParameters")
    if isinstance(qs, dict):
        return {str(k): str(v) for k, v in qs.items() if v is not None}
    return {}


def _route(path, snapshot):
    if path == "/health":
        return _json_response(
            200,
            {
                "status": "ok",
                "snapshot": {
                    "loaded": True,
                    "generated_at": snapshot.get("generated_at"),
                    "source": snapshot.get("source"),
                },
                "aemet_key": _aemet_key_configured(),
            },
        )

    if path == "/municipios":
        return _json_response(
            200,
            {
                "generado_en": snapshot.get("generated_at"),
                "fuente": snapshot.get("source"),
                "municipios": snapshot.get("municipios", []),
            },
        )

    if path.startswith("/prediccion/"):
        municipio_id = path[len("/prediccion/") :].strip("/")
        municipio = _municipio(snapshot, municipio_id)
        if municipio is None:
            return _json_response(
                404,
                {
                    "detail": f"Municipio '{municipio_id}' no encontrado en el snapshot"
                },
            )
        dias = sorted(
            (
                p
                for p in snapshot.get("predicciones", [])
                if p.get("municipio_id") == municipio_id
            ),
            key=lambda p: p.get("fecha") or "",
        )[:7]
        return _json_response(
            200,
            {
                "generado_en": snapshot.get("generated_at"),
                "fuente": snapshot.get("source"),
                "municipio": municipio,
                "dias": [_dia(d) for d in dias],
            },
        )

    return _json_response(404, {"detail": "Not Found"})


def handler(event, context):
    try:
        path = _path_of(event)
        query = _query_of(event)
        # El panel no necesita snapshot: si S3 falla, su JavaScript mostrará
        # el error al pedir /municipios.
        if path in ("/", ""):
            try:
                return _html_response(200, _index_html())
            except Exception as exc:
                return _html_response(
                    500,
                    f"<h1>No se pudo cargar el panel</h1><p>{exc}</p>",
                )

        # Búsqueda y predicción externa: no dependen del snapshot.
        if path == "/buscar":
            q = str(query.get("q") or "").strip()
            if len(q) < 2:
                return _json_response(422, {"detail": "q debe tener al menos 2 caracteres"})
            return _buscar(q)
        if path == "/prediccion-externa":
            return _prediccion_externa(query)

        try:
            snapshot = _load_snapshot()
        except Exception as exc:
            if path == "/health":
                return _json_response(
                    200,
                    {
                        "status": "degraded",
                        "snapshot": {"loaded": False, "error": str(exc)},
                        "aemet_key": _aemet_key_configured(),
                    },
                )
            return _json_response(503, {"detail": str(exc)})
        return _route(path, snapshot)
    except Exception as exc:  # noqa: BLE001 - diagnóstico del emulador
        import traceback

        return _json_response(
            500,
            {
                "detail": str(exc),
                "trace": traceback.format_exc()[-1500:],
                "rawPath": event.get("rawPath") if isinstance(event, dict) else None,
                "eventKeys": sorted(event) if isinstance(event, dict) else None,
            },
        )
