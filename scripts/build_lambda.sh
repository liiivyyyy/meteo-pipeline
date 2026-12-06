#!/usr/bin/env bash
# Empaqueta la Lambda en build/lambda.zip.
#
# Las ruedas de pydantic-core son binarias. Para que el ZIP funcione en el
# runtime Python 3.12 x86_64 de Lambda, se instalan explícitamente ruedas
# manylinux x86_64 para CPython 3.12, independientemente de la máquina que
# ejecute este script (portátil ARM, macOS, CI...).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

BUILD_DIR="$ROOT_DIR/build/lambda"
ZIP_FILE="$ROOT_DIR/build/lambda.zip"
PYTHON_BIN="${PYTHON:-python3}"

rm -rf "$BUILD_DIR" "$ZIP_FILE"
mkdir -p "$BUILD_DIR"

echo "==> Instalando dependencias para CPython 3.12 / manylinux x86_64"
"$PYTHON_BIN" -m pip install \
  --quiet \
  --target "$BUILD_DIR" \
  --platform manylinux2014_x86_64 \
  --implementation cp \
  --python-version 3.12 \
  --abi cp312 \
  --only-binary=:all: \
  -r requirements-lambda.txt

echo "==> Copiando código fuente"
cp -R src "$BUILD_DIR/src"
find "$BUILD_DIR" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$BUILD_DIR" -name '*.pyc' -delete

echo "==> Generando ZIP"
"$PYTHON_BIN" scripts/make_zip.py "$BUILD_DIR" "$ZIP_FILE"

echo "==> Handler: src.api.lambda_handler.handler"
