"""Carga y caché del snapshot que consume la API."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path

from src import storage
from src.models import Snapshot
from src.settings import get_settings


class SnapshotUnavailable(RuntimeError):
    """No hay snapshot disponible (local ni en S3)."""


def _default_loader() -> Snapshot:
    settings = get_settings()
    if settings.snapshot_file:
        return Snapshot.model_validate(
            json.loads(Path(settings.snapshot_file).read_text(encoding="utf-8"))
        )
    if settings.snapshot_bucket:
        client = storage.s3_client(settings.aws_region)
        key = storage.latest_snapshot_key(
            settings.snapshot_bucket, settings.snapshot_prefix, client=client
        )
        data = storage.download_json(settings.snapshot_bucket, key, client=client)
        return Snapshot.model_validate(data)
    # Comodidad en local: si no se ha configurado nada, usa el snapshot más
    # reciente de snapshots/. En Lambda esa carpeta no existe y se usa S3.
    local = sorted(Path(settings.snapshot_dir).glob("*.json"))
    if local:
        return Snapshot.model_validate(
            json.loads(local[-1].read_text(encoding="utf-8"))
        )
    raise SnapshotUnavailable(
        "Configura SNAPSHOT_FILE (local) o SNAPSHOT_BUCKET (S3) para servir datos"
    )


class SnapshotStore:
    """Cachea el snapshot durante `ttl` segundos para no golpear S3 en cada request."""

    def __init__(
        self, loader: Callable[[], Snapshot] | None = None, *, ttl: float = 60.0
    ) -> None:
        self._loader = loader or _default_loader
        self._ttl = ttl
        self._cached: Snapshot | None = None
        self._loaded_at = 0.0
        self._lock = threading.Lock()

    def get(self) -> Snapshot:
        now = time.monotonic()
        cached = self._cached
        if cached is not None and now - self._loaded_at < self._ttl:
            return cached
        with self._lock:
            now = time.monotonic()
            if self._cached is not None and now - self._loaded_at < self._ttl:
                return self._cached
            snapshot = self._loader()
            self._cached = snapshot
            self._loaded_at = now
            return snapshot

    def invalidate(self) -> None:
        with self._lock:
            self._cached = None
            self._loaded_at = 0.0
