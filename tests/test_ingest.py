from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError
from src.aemet import AemetClient, AemetError, parse_prediccion
from src.http import NonRetryableHttpError, get_json
from src.ingest import collect, run, write_snapshot
from src.models import Snapshot
from src.municipios import MUNICIPIOS
from src.openmeteo import describe_weather_code
from src.openmeteo import parse_prediccion as parse_openmeteo
from src.settings import Settings

AEMET_URL = "https://opendata.aemet.es/opendata/api/prediccion/especifica/municipio/diaria/28079"


class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None) -> None:
        self.status_code = status_code
        self._payload = payload
        self.encoding = "utf-8"

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class MappingSession:
    """Devuelve respuestas según la URL y registra las llamadas."""

    def __init__(self, mapping: dict) -> None:
        self.mapping = mapping
        self.urls: list[str] = []

    def get(self, url, **_kwargs):
        self.urls.append(url)
        value = self.mapping[url]
        if isinstance(value, Exception):
            raise value
        if isinstance(value, FakeResponse):
            return value
        return FakeResponse(200, value)


class SequenceSession:
    def __init__(self, responses: list) -> None:
        self.responses = list(responses)
        self.calls = 0

    def get(self, *_args, **_kwargs):
        self.calls += 1
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def envelope(datos_url: str) -> dict:
    return {"descripcion": "exito", "estado": 200, "datos": datos_url, "metadatos": "x"}


def test_parse_aemet_fixture(aemet_payload):
    dias = parse_prediccion("28079", aemet_payload)

    assert len(dias) == 3
    primero = dias[0]
    assert primero.municipio_id == "28079"
    assert primero.fecha == date(2026, 12, 6)
    assert primero.temp_max == 12
    assert primero.temp_min == 4
    assert primero.prob_precipitacion == 40
    assert primero.humedad_media == 55
    assert primero.viento_kmh == 15
    assert primero.descripcion == "Nuboso"
    assert dias[1].temp_max == 13.5


def test_aemet_client_hace_dos_saltos(aemet_payload):
    session = MappingSession(
        {
            AEMET_URL: envelope("https://example.test/datos/28079"),
            "https://example.test/datos/28079": aemet_payload,
        }
    )
    client = AemetClient("clave-falsa", session=session, pause=0)

    dias = client.fetch_prediccion("28079")

    assert len(dias) == 3
    assert session.urls == [AEMET_URL, "https://example.test/datos/28079"]


def test_aemet_client_resuelve_url_anidada(aemet_payload):
    session = MappingSession(
        {
            AEMET_URL: envelope("https://example.test/datos/28079"),
            "https://example.test/datos/28079": "https://example.test/datos/28079/real",
            "https://example.test/datos/28079/real": aemet_payload,
        }
    )
    client = AemetClient("clave-falsa", session=session, pause=0)

    assert len(client.fetch_prediccion("28079")) == 3
    assert len(session.urls) == 3


def test_aemet_404_no_se_reintenta():
    session = MappingSession(
        {AEMET_URL: {"estado": 404, "descripcion": "No hay datos", "datos": ""}}
    )
    client = AemetClient("clave-falsa", session=session, pause=0)

    with pytest.raises(AemetError, match="404"):
        client.fetch_prediccion("28079")
    assert len(session.urls) == 1


def test_temperaturas_incoherentes_fallan_en_validacion(aemet_payload):
    payload = json.loads(json.dumps(aemet_payload))
    payload[0]["prediccion"]["dia"][0]["temperatura"] = {"maxima": 1, "minima": 10}

    with pytest.raises(ValidationError, match="temp_max"):
        parse_prediccion("28079", payload)


def test_get_json_reintenta_con_backoff():
    sleeps: list[float] = []
    session = SequenceSession(
        [FakeResponse(500), FakeResponse(429), FakeResponse(200, {"ok": True})]
    )

    assert get_json("https://example.test", session=session, sleep=sleeps.append) == {"ok": True}
    assert session.calls == 3
    assert 1.0 <= sleeps[0] < 1.3
    assert 2.0 <= sleeps[1] < 2.5


def test_get_json_no_reintenta_4xx():
    session = SequenceSession([FakeResponse(404)])
    sleeps: list[float] = []

    with pytest.raises(NonRetryableHttpError):
        get_json("https://example.test", session=session, sleep=sleeps.append)

    assert session.calls == 1
    assert sleeps == []


def test_get_json_agota_reintentos():
    session = SequenceSession([FakeResponse(503)] * 4)

    with pytest.raises(Exception, match="4 intentos"):
        get_json("https://example.test", session=session, sleep=lambda _: None)

    assert session.calls == 4


def test_collect_deduplica_por_municipio_y_fecha(aemet_payload):
    payload = json.loads(json.dumps(aemet_payload))
    payload[0]["prediccion"]["dia"].append(payload[0]["prediccion"]["dia"][0])
    session = MappingSession(
        {
            AEMET_URL: envelope("https://example.test/datos/28079"),
            "https://example.test/datos/28079": payload,
        }
    )

    municipios, dias = collect(
        "aemet",
        api_key="clave-falsa",
        session=session,
        pause=0,
        municipios=[MUNICIPIOS[0]],
    )

    assert municipios == [MUNICIPIOS[0]]
    assert len(dias) == 3


def test_parse_openmeteo(openmeteo_payload):
    dias = parse_openmeteo("28079", openmeteo_payload)

    assert len(dias) == 2
    assert dias[0].fecha == date(2026, 12, 6)
    assert dias[0].temp_max == 10.8
    assert dias[0].prob_precipitacion == 3
    assert dias[0].descripcion == "Parcialmente nuboso"
    assert describe_weather_code(95) == "Tormenta"


def test_write_snapshot_nombra_por_fecha(aemet_payload, tmp_path):
    dias = parse_prediccion("28079", aemet_payload)
    snapshot = Snapshot(
        generated_at=datetime(2026, 12, 6, 5, 0, tzinfo=UTC),
        source="aemet",
        municipios=[MUNICIPIOS[0]],
        predicciones=dias,
    )

    path = write_snapshot(snapshot, tmp_path)

    assert path.name == "2026-12-06.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["source"] == "aemet"
    assert data["predicciones"][0]["fecha"] == "2026-12-06"


def test_run_dry_run_no_toca_base_de_datos(aemet_payload, tmp_path):
    session = MappingSession(
        {
            AEMET_URL: envelope("https://example.test/datos/28079"),
            "https://example.test/datos/28079": aemet_payload,
        }
    )
    settings = Settings(
        database_url=None,
        snapshot_bucket=None,
        snapshot_prefix="snapshots/",
        snapshot_file=None,
        snapshot_dir=str(tmp_path),
        aemet_api_key="clave-falsa",
        aemet_param_name=None,
        aws_region="eu-west-1",
        data_source="aemet",
    )

    result = run(
        source="aemet",
        api_key="clave-falsa",
        dry_run=True,
        settings=settings,
        session=session,
        municipios=[MUNICIPIOS[0]],
        snapshot_dir=str(tmp_path),
        pause=0,
    )

    assert result.status == "dry-run"
    assert result.rows_written == 0
    assert result.dias == 3
    assert (tmp_path / "2026-12-06.json").exists() or list(tmp_path.glob("*.json"))


def test_effective_source_auto_sin_clave_usa_openmeteo():
    settings = Settings(
        database_url=None,
        snapshot_bucket=None,
        snapshot_prefix="snapshots/",
        snapshot_file=None,
        snapshot_dir="snapshots",
        aemet_api_key=None,
        aemet_param_name=None,
        aws_region="eu-west-1",
        data_source="auto",
    )

    assert settings.effective_source == "open-meteo"
