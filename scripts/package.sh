#!/usr/bin/env bash
# Build a flat .ankiaddon zip for AnkiWeb upload (see addon-docs.ankiweb.net/sharing.html).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

DIST="$ROOT/dist"
FILES=(__init__.py phonon.py phonon_ui.py phonon_worker.py manifest.json config.json config.md ankiweb.md)

for f in "${FILES[@]}"; do
  if [[ ! -f "$f" ]]; then
    echo "Missing required file: $f" >&2
    exit 1
  fi
done

find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
find . -name '*.pyc' -delete 2>/dev/null || true

version="$(python3 -c "import json; print(json.load(open('manifest.json'))['human_version'])")"
name="cards-gpt-simple"
out="$DIST/${name}-${version}.ankiaddon"

mkdir -p "$DIST"
rm -f "$out"
zip -j "$out" "${FILES[@]}"

echo "Created $out"
echo "Contents:"
unzip -l "$out"
