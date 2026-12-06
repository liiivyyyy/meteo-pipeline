#!/usr/bin/env python3
"""Regenera openapi.json a partir de la app FastAPI (fuente de verdad)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.api.main import app  # noqa: E402


def main() -> int:
    target = ROOT / "openapi.json"
    target.write_text(
        json.dumps(app.openapi(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"openapi.json actualizado: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
