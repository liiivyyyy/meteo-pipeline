from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from src.api.main import create_app
from src.api.snapshot_store import SnapshotStore, SnapshotUnavailable
from src.http import HttpError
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


GEOCODING_PAYLOAD = {
    "results": [
        {
            "id": 2,
            "name": "Toledo",
            "latitude": 41.6,
            "longitude": -83.6,
            "country_code": "US",
            "country": "United States",
            "admin1": "Ohio",
            "admin2": "Lucas",
            "population": 270_000,
        },
        {
            "id": 1,
            "name": "Toledo",
            "latitude": 39.8581,
            "longitude": -4.0226,
            "country_code": "ES",
            "country": "Spain",
            "admin1": "Castilla-La Mancha",
            "admin2": "Toledo",
            "population": 85_000,
        },
    ]
}


def test_buscar_prioriza_espana_y_mapea_provincia(monkeypatch):
    def fake_get_json(url, **kwargs):
        assert "geocoding-api.open-meteo.com" in url
        assert kwargs["params"]["name"] == "toledo"
        return GEOCODING_PAYLOAD

    monkeypatch.setattr("src.api.external.get_json", fake_get_json)
    client = TestClient(create_app(store=SnapshotStore(loader=lambda: build_snapshot())))

    response = client.get("/buscar", params={"q": "toledo"})

    assert response.status_code == 200
    resultados = response.json()["resultados"]
    assert [r["id"] for r in resultados] == ["ext-1", "ext-2"]
    assert resultados[0]["provincia"] == "Toledo, Castilla-La Mancha"
    assert resultados[0]["pais"] == "España"
    assert resultados[1]["pais"] == "United States"


def test_buscar_sin_resultados(monkeypatch):
    monkeypatch.setattr("src.api.external.get_json", lambda *_a, **_k: {})
    client = TestClient(create_app(store=SnapshotStore(loader=lambda: build_snapshot())))

    response = client.get("/buscar", params={"q": "inexistente"})

    assert response.status_code == 200
    assert response.json()["resultados"] == []


def test_buscar_valida_query(monkeypatch):
    monkeypatch.setattr(
        "src.api.external.get_json",
        lambda *_a, **_k: pytest.fail("no debería llamarse"),
    )
    client = TestClient(create_app(store=SnapshotStore(loader=lambda: build_snapshot())))

    assert client.get("/buscar", params={"q": "a"}).status_code == 422
    assert client.get("/buscar").status_code == 422


def test_buscar_propaga_error_de_open_meteo(monkeypatch):
    def boom(*_args, **_kwargs):
        raise HttpError("timeout")

    monkeypatch.setattr("src.api.external.get_json", boom)
    client = TestClient(create_app(store=SnapshotStore(loader=lambda: build_snapshot())))

    response = client.get("/buscar", params={"q": "toledo"})

    assert response.status_code == 502
    assert "Open-Meteo" in response.json()["detail"]


FORECAST_PAYLOAD = {
    "daily": {
        "time": ["2026-12-09", "2026-12-10"],
        "temperature_2m_max": [12.4, 13.1],
        "temperature_2m_min": [2.2, 3.0],
        "precipitation_probability_max": [23.6, None],
        "wind_speed_10m_max": [18.5, 9.0],
        "weather_code": [95, 0],
    }
}


def test_prediccion_externa_mapea_dias(monkeypatch):
    def fake_get_json(url, **kwargs):
        assert "api.open-meteo.com" in url
        assert kwargs["params"]["latitude"] == 39.8581
        assert kwargs["params"]["longitude"] == -4.0226
        return FORECAST_PAYLOAD

    monkeypatch.setattr("src.api.external.get_json", fake_get_json)
    client = TestClient(create_app(store=SnapshotStore(loader=lambda: build_snapshot())))

    response = client.get(
        "/prediccion-externa",
        params={
            "id": "ext-1",
            "lat": 39.8581,
            "lon": -4.0226,
            "nombre": "Toledo",
            "provincia": "Toledo, Castilla-La Mancha",
            "pais": "España",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["fuente"] == "open-meteo (en vivo)"
    assert body["municipio"]["id"] == "ext-1"
    assert body["municipio"]["nombre"] == "Toledo"
    assert [dia["fecha"] for dia in body["dias"]] == ["2026-12-09", "2026-12-10"]
    assert body["dias"][0]["descripcion"] == "Tormenta"
    assert body["dias"][0]["prob_precipitacion"] == 24
    assert body["dias"][1]["prob_precipitacion"] is None


def test_prediccion_externa_valida_coordenadas(monkeypatch):
    monkeypatch.setattr(
        "src.api.external.get_json",
        lambda *_a, **_k: pytest.fail("no debería llamarse"),
    )
    client = TestClient(create_app(store=SnapshotStore(loader=lambda: build_snapshot())))

    response = client.get(
        "/prediccion-externa",
        params={"id": "ext-1", "lat": 999, "lon": 0, "nombre": "X"},
    )

    assert response.status_code == 422


def test_prediccion_externa_datos_invalidos_devuelve_502(monkeypatch):
    monkeypatch.setattr(
        "src.api.external.get_json",
        lambda *_a, **_k: {
            "daily": {
                "time": ["no-es-una-fecha"],
                "temperature_2m_max": [12],
                "temperature_2m_min": [1],
            }
        },
    )
    client = TestClient(create_app(store=SnapshotStore(loader=lambda: build_snapshot())))

    response = client.get(
        "/prediccion-externa",
        params={"id": "ext-1", "lat": 39.8, "lon": -4.0, "nombre": "Toledo"},
    )

    assert response.status_code == 502


def test_openapi_documenta_endpoints_externos():
    app = create_app(store=SnapshotStore(loader=lambda: build_snapshot(), ttl=0))

    paths = app.openapi()["paths"]
    assert "/buscar" in paths
    assert "/prediccion-externa" in paths
    assert "502" in paths["/buscar"]["get"]["responses"]
