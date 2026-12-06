"""Configuración leída de variables de entorno o de SSM Parameter Store."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

DEFAULT_SNAPSHOT_PREFIX = "snapshots/"
DEFAULT_SNAPSHOT_DIR = "snapshots"
DEFAULT_REGION = "eu-west-1"
VALID_SOURCES = ("aemet", "open-meteo", "auto")


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None:
        return default
    value = value.strip()
    return value or default


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    snapshot_bucket: str | None
    snapshot_prefix: str
    snapshot_file: str | None
    snapshot_dir: str
    aemet_api_key: str | None
    aemet_param_name: str | None
    aws_region: str
    data_source: str

    @property
    def effective_source(self) -> str:
        """Resuelve `auto` sin ocultar una configuración inválida."""
        source = self.data_source.lower()
        if source not in VALID_SOURCES:
            raise ValueError(
                f"DATA_SOURCE={source!r} no válido; usa uno de {', '.join(VALID_SOURCES)}"
            )
        if source == "auto":
            return "aemet" if self.aemet_api_key else "open-meteo"
        return source


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        database_url=_env("DATABASE_URL"),
        snapshot_bucket=_env("SNAPSHOT_BUCKET"),
        snapshot_prefix=_env("SNAPSHOT_PREFIX", DEFAULT_SNAPSHOT_PREFIX) or DEFAULT_SNAPSHOT_PREFIX,
        snapshot_file=_env("SNAPSHOT_FILE"),
        snapshot_dir=_env("SNAPSHOT_DIR", DEFAULT_SNAPSHOT_DIR) or DEFAULT_SNAPSHOT_DIR,
        aemet_api_key=_env("AEMET_API_KEY"),
        aemet_param_name=_env("AEMET_PARAM_NAME"),
        aws_region=_env("AWS_REGION", DEFAULT_REGION) or DEFAULT_REGION,
        data_source=_env("DATA_SOURCE", "auto") or "auto",
    )


@lru_cache(maxsize=8)
def read_ssm_parameter(name: str, region: str) -> str:
    """Lee un SecureString de SSM. Se cachea durante la vida del contenedor."""
    import boto3

    client = boto3.client("ssm", region_name=region)
    response = client.get_parameter(Name=name, WithDecryption=True)
    return response["Parameter"]["Value"]


def get_aemet_api_key(settings: Settings | None = None) -> str | None:
    """Devuelve la clave de AEMET: entorno primero, SSM después."""
    settings = settings or get_settings()
    if settings.aemet_api_key:
        return settings.aemet_api_key
    if settings.aemet_param_name:
        return read_ssm_parameter(settings.aemet_param_name, settings.aws_region)
    return None
