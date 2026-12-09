#!/usr/bin/env bash
# Empaqueta el handler mínimo para AWS Emulator.
#
# NO se usa en AWS: allí el handler es `src.api.lambda_handler.handler` con
# FastAPI/Mangum. El runtime del emulador (RustPython) no puede importar
# pydantic-core, así que este ZIP contiene solo `handler.py` y usa `boto3`.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

BUILD_DIR="$ROOT_DIR/build/lambda-emulator"
ZIP_FILE="$ROOT_DIR/build/lambda-emulator.zip"
PYTHON_BIN="${PYTHON:-python3}"

rm -rf "$BUILD_DIR" "$ZIP_FILE"
mkdir -p "$BUILD_DIR/static"
cp "$ROOT_DIR/scripts/emulator/handler.py" "$BUILD_DIR/handler.py"
cp "$ROOT_DIR/src/api/static/index.html" "$BUILD_DIR/static/index.html"

"$PYTHON_BIN" scripts/make_zip.py "$BUILD_DIR" "$ZIP_FILE"

echo "==> Handler: handler.handler"
