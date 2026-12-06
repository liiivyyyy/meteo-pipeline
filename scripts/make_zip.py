#!/usr/bin/env python3
"""Crea un ZIP reproducible con entradas relativas (sin './' ni __pycache__)."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path


def build(source: Path, target: Path) -> None:
    source = source.resolve()
    target = target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(source.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(source)
            if "__pycache__" in relative.parts or path.suffix == ".pyc":
                continue
            archive.write(path, relative.as_posix())
    print(f"ZIP creado: {target} ({target.stat().st_size / 1024:.0f} KiB)")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("Uso: make_zip.py <directorio_origen> <fichero.zip>", file=sys.stderr)
        raise SystemExit(2)
    build(Path(sys.argv[1]), Path(sys.argv[2]))
