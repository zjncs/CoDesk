#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
python_bin="${CODESK_BUILD_PYTHON:-python3}"
build_dir="$(mktemp -d)"
trap 'rm -rf "$build_dir"' EXIT
"$python_bin" -m venv "$build_dir/venv"
"$build_dir/venv/bin/python" -m pip install . 'pyinstaller>=6.11,<7'
mkdir -p bin
swiftc -O scripts/codesk_ocr.swift -o bin/codesk-ocr -framework Vision -framework AppKit -framework Foundation
PYINSTALLER_CONFIG_DIR="$build_dir/cache" "$build_dir/venv/bin/python" -m PyInstaller \
  --noconfirm --clean --onedir --name codesk-engine --paths src \
  --workpath "$build_dir/work" --specpath "$build_dir" --distpath bin \
  --collect-submodules uvicorn --collect-data codesk --add-data "$PWD/src/codesk/prompts:codesk/prompts" run.py
