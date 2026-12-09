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

CACHE_TTL_SECONDS = 60
_CACHE = {"at": 0.0, "key": None, "snapshot": None}
_HTML = {"body": None}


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


def _path_of(event):
    path = event.get("rawPath") or event.get("path") or "/"
    if "requestContext" in event and "http" in event["requestContext"]:
        path = event["requestContext"]["http"].get("path", path)
    path = urllib.parse.unquote(path.split("?")[0])
    # AWS Emulator publica la Function URL bajo /_aws/lambda-url/<id>/...
    marker = "/_aws/lambda-url/"
    if marker in path:
        remainder = path.split(marker, 1)[1]
        path = "/" + remainder.split("/", 1)[1] if "/" in remainder else "/"
    while "//" in path:
        path = path.replace("//", "/")
    return path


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
