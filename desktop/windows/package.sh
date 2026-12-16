#!/bin/bash
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
# Windows x86_64 package: the agent, esporga_runner.exe and the embeddable CPython it runs on. The server serves it as
# windows/latest-x86_64.
# usage: package.sh    env: RUNNER (the built esporga_runner.exe; by default build-windows/esporga_runner.exe of
#                           ESPORGA_RUNNER_DIR or of the esporga-runner checkout beside this one), PYZIP (the CPython
#                           embeddable zip; downloaded from python.org when unset), ESPORGA_DIST (./dist)
set -euo pipefail
cd "$(dirname "$0")"
PY_VERSION=3.13.12
if [ -z "${RUNNER:-}" ]; then
    for d in "${ESPORGA_RUNNER_DIR:-}" ../../../runner ../../../esporga-runner; do
        [ -n "$d" ] && [ -f "$d/build-windows/esporga_runner.exe" ] && { RUNNER=$d/build-windows/esporga_runner.exe; break; }
    done
fi
RUNNER=${RUNNER:-build-windows/esporga_runner.exe}
[ -f "$RUNNER" ] || { echo "no runner at $RUNNER: build esporga-runner for Windows or set RUNNER" >&2; exit 1; }
DIST=$(mkdir -p "${ESPORGA_DIST:-dist}" && cd "${ESPORGA_DIST:-dist}" && pwd)/windows
VER=$(python3 -c "import re;print(re.search(r\"VERSION = '([0-9.]+)'\", open('esporga_agent.py').read()).group(1))")
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
if [ -z "${PYZIP:-}" ]; then
    PYZIP=$tmp/python-embed.zip
    curl -fsSL "https://www.python.org/ftp/python/$PY_VERSION/python-$PY_VERSION-embed-amd64.zip" -o "$PYZIP"
fi
mkdir -p "$tmp/esporga/python"
cp esporga_agent.py "$tmp/esporga/"
x86_64-w64-mingw32-strip -s -o "$tmp/esporga/esporga_runner.exe" "$RUNNER"
unzip -q "$PYZIP" -d "$tmp/esporga/python"
echo "$VER" > "$tmp/esporga/VERSION"
mkdir -p "$DIST"
rm -f "$DIST/esporga-windows-x86_64-$VER.zip"
(cd "$tmp" && python3 -m zipfile -c "$DIST/esporga-windows-x86_64-$VER.zip" esporga)
cp install.ps1 "$DIST/install.ps1"
ls -la "$DIST"
