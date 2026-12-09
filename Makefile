.PHONY: help setup up down reset migrate test lint ingest api report openapi lambda lambda-emulator aws-setup aws-teardown clean

SYSTEM_PYTHON ?= python3
VENV_PY := $(wildcard .venv/bin/python)
PYTHON ?= $(if $(VENV_PY),$(VENV_PY),$(SYSTEM_PYTHON))
DATABASE_URL ?= postgresql://meteo:meteo@localhost:5432/meteo
export DATABASE_URL

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

setup: ## Crea .venv e instala dependencias de desarrollo
	$(SYSTEM_PYTHON) -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -r requirements-dev.txt

up: ## Levanta Postgres y aplica migraciones
	./scripts/local_up.sh

down: ## Para Postgres (conserva el volumen)
	docker compose down

reset: ## Borra el volumen de Postgres y vuelve a levantar
	./scripts/local_up.sh --reset

migrate: ## Aplica sql/*.sql sobre la base existente
	./scripts/local_up.sh --migrate-only

test: ## Ejecuta pytest (los tests de BD se saltan sin DATABASE_URL)
	$(PYTHON) -m pytest -q

lint: ## Ejecuta ruff
	$(PYTHON) -m ruff check .

ingest: ## Ingesta real: AEMET si hay clave, Open-Meteo si no
	$(PYTHON) -m src.ingest

report: ## Genera reports/YYYY-MM-DD.md desde PostgreSQL
	$(PYTHON) -m src.report

api: ## Sirve la API en local (http://127.0.0.1:8000/docs)
	$(PYTHON) -m uvicorn src.api.main:app --reload --port 8000

openapi: ## Regenera openapi.json desde la app
	$(PYTHON) scripts/export_openapi.py

lambda: ## Empaqueta build/lambda.zip para AWS Lambda
	./scripts/build_lambda.sh

lambda-emulator: ## Empaqueta el handler mínimo para AWS Emulator
	./scripts/build_lambda_emulator.sh

aws-setup: ## Crea los recursos AWS (requiere AWS CLI configurado)
	./scripts/aws_setup.sh

aws-teardown: ## Destruye los recursos AWS del proyecto
	./scripts/aws_teardown.sh

clean: ## Borra artefactos locales
	rm -rf build .pytest_cache .ruff_cache reports snapshots
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
