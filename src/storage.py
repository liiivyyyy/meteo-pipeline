"""Subida y lectura de snapshots en S3."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def s3_client(region: str | None = None):
    """Crea un cliente S3. boto3 se importa aquí para no cargarlo en tests."""
    import boto3

    return boto3.client("s3", region_name=region or os.environ.get("AWS_REGION"))


def _client(region: str | None = None):
    return s3_client(region)


def upload_file(
    path: str | Path,
    bucket: str,
    key: str,
    *,
    client=None,
    content_type: str = "application/json",
) -> str:
    """Sube un fichero y devuelve el objeto `s3://bucket/key`."""
    client = client or _client()
    client.upload_file(
        str(path),
        bucket,
        key,
        ExtraArgs={"ContentType": content_type},
    )
    return f"s3://{bucket}/{key}"


def list_snapshot_keys(bucket: str, prefix: str = "snapshots/", *, client=None) -> list[str]:
    """Lista claves bajo el prefijo (paginado) ordenadas de más antigua a más nueva."""
    client = client or _client()
    paginator = client.get_paginator("list_objects_v2")
    keys: list[str] = []
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            key = item.get("Key", "")
            if key.endswith(".json"):
                keys.append(key)
    return sorted(keys)


def latest_snapshot_key(bucket: str, prefix: str = "snapshots/", *, client=None) -> str:
    keys = list_snapshot_keys(bucket, prefix, client=client)
    if not keys:
        raise FileNotFoundError(f"No hay snapshots en s3://{bucket}/{prefix}")
    return keys[-1]


def download_json(bucket: str, key: str, *, client=None) -> dict[str, Any]:
    client = client or _client()
    response = client.get_object(Bucket=bucket, Key=key)
    return json.loads(response["Body"].read().decode("utf-8"))
