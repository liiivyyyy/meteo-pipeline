"""Municipios cubiertos por el pipeline y sus coordenadas para Open-Meteo."""

from __future__ import annotations

from src.models import Municipio

MUNICIPIOS: list[Municipio] = [
    Municipio(id="28079", nombre="Madrid", provincia="Madrid"),
    Municipio(id="08019", nombre="Barcelona", provincia="Barcelona"),
    Municipio(id="46250", nombre="Valencia", provincia="Valencia"),
    Municipio(id="41091", nombre="Sevilla", provincia="Sevilla"),
    Municipio(id="50297", nombre="Zaragoza", provincia="Zaragoza"),
]

# Latitud/longitud aproximadas del centro urbano. Solo las usa Open-Meteo.
COORDENADAS: dict[str, tuple[float, float]] = {
    "28079": (40.4168, -3.7038),
    "08019": (41.3874, 2.1686),
    "46250": (39.4699, -0.3763),
    "41091": (37.3891, -5.9845),
    "50297": (41.6488, -0.8891),
}
