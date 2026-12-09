from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from src.api.main import create_app
from src.api.snapshot_store import SnapshotStore, SnapshotUnavailable
from src.models import PrediccionDia, Snapshot
from src.municipios import MUNICIPIOS

GENERADO = datetime(2026, 12, 6, 5, 0, tzinfo=UTC)


def build_snapshot() -> Snapshot:
    predicciones = [
        PrediccionDia(
            municipio_id=municipio.id,
            fecha=datetime(2026, 12, 6 + dia, tzinfo=UTC).date(),
            temp_max=10 + dia,
            temp_min=2 + dia,
            prob_precipitacion=10 * dia,
            humedad_media=55,
            viento_kmh=12.0,
            descripcion="Despejado",
        )
        for municipio in MUNICIPIOS
        for dia in range(3)
    ]
    return Snapshot(
        generated_at=GENERADO,
        source="aemet",
        municipios=MUNICIPIOS,
        predicciones=predicciones,
    )


@pytest.fixture
def client() -> TestClient:
    snapshot = build_snapshot()
    store = SnapshotStore(loader=lambda: snapshot, ttl=0)
    return TestClient(create_app(store=store))


def test_municipios(client):
    response = client.get("/municipios")

    assert response.status_code == 200
    body = response.json()
    assert len(body["municipios"]) == 5
    assert body["municipios"][0]["id"] == "28079"
    assert body["fuente"] == "aemet"


def test_prediccion_ordenada(client):
    response = client.get("/prediccion/28079")

    assert response.status_code == 200
    body = response.json()
    assert body["municipio"]["nombre"] == "Madrid"
    assert len(body["dias"]) == 3
    assert [dia["fecha"] for dia in body["dias"]] == [
        "2026-12-06",
        "2026-12-07",
        "2026-12-08",
    ]
    assert body["dias"][0]["temp_max"] == 10


def test_prediccion_inexistente_devuelve_404(client):
    response = client.get("/prediccion/99999")

    assert response.status_code == 404
    assert "no encontrado" in response.json()["detail"]


def test_health_sin_snapshot_no_rompe(client):
    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["snapshot"]["loaded"] is True
    assert body["aemet_key"] is False


def test_health_degradado_sin_snapshot(monkeypatch):
    def boom():
        raise SnapshotUnavailable("sin snapshot")

    app = create_app(store=SnapshotStore(loader=boom, ttl=0))
    client = TestClient(app)

    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "degraded"

    response = client.get("/municipios")
    assert response.status_code == 503
    assert "sin snapshot" in response.json()["detail"]


def test_openapi_documenta_404():
    app = create_app(store=SnapshotStore(loader=lambda: build_snapshot(), ttl=0))
    spec = app.openapi()

    operacion = spec["paths"]["/prediccion/{municipio_id}"]["get"]
    assert "404" in operacion["responses"]
    assert operacion["responses"]["404"]["description"]


def test_root_sirve_el_panel_html(client):
    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Meteo Pipeline" in response.text
    assert 'id="buscar"' in response.text


def test_openapi_enlaza_al_panel():
    app = create_app(store=SnapshotStore(loader=lambda: build_snapshot(), ttl=0))

    descripcion = app.openapi()["info"]["description"]
    assert "Panel visual" in descripcion
    assert "(/)" in descripcion
