import os
from pathlib import Path

import pytest
from src.settings import get_settings, read_ssm_parameter

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _aislar_entorno(monkeypatch):
    """Evita que .env/CI filtre configuración entre tests."""
    for name in (
        "AEMET_API_KEY",
        "AEMET_PARAM_NAME",
        "SNAPSHOT_FILE",
        "SNAPSHOT_BUCKET",
        "SNAPSHOT_PREFIX",
        "SNAPSHOT_DIR",
        "DATA_SOURCE",
    ):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    read_ssm_parameter.cache_clear()
    yield
    get_settings.cache_clear()
    read_ssm_parameter.cache_clear()


@pytest.fixture
def aemet_payload():
    import json

    return json.loads((FIXTURES / "aemet_28079.json").read_text(encoding="utf-8"))


@pytest.fixture
def openmeteo_payload():
    import json

    return json.loads((FIXTURES / "openmeteo_madrid.json").read_text(encoding="utf-8"))


@pytest.fixture
def db_url():
    url = os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("DATABASE_URL no definida: test de integración omitido")
    return url


@pytest.fixture
def conn(db_url):
    from src import db

    try:
        connection = db.connect(db_url)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"PostgreSQL no disponible: {exc}")

    db.apply_migrations(connection)
    connection.execute("TRUNCATE ingestas, predicciones, municipios RESTART IDENTITY CASCADE")
    connection.commit()
    yield connection
    connection.rollback()
    connection.close()
