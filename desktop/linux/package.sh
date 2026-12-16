#!/bin/bash
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
# Linux package: the agent and esporga_runner. The server serves it as linux/latest-<arch>.
# usage: package.sh    env: RUNNER (the built esporga_runner; by default build/esporga_runner of ESPORGA_RUNNER_DIR or
#                           of the esporga-runner checkout beside this one), ARCH (x86_64), STRIP (strip), ESPORGA_DIST (./dist)
set -euo pipefail
cd "$(dirname "$0")"
ARCH=${ARCH:-x86_64}
if [ -z "${RUNNER:-}" ]; then
    for d in "${ESPORGA_RUNNER_DIR:-}" ../../../runner ../../../esporga-runner; do
        [ -n "$d" ] && [ -f "$d/build/esporga_runner" ] && { RUNNER=$d/build/esporga_runner; break; }
    done
fi
RUNNER=${RUNNER:-build/esporga_runner}
STRIP=${STRIP:-strip}
DIST=$(mkdir -p "${ESPORGA_DIST:-dist}" && cd "${ESPORGA_DIST:-dist}" && pwd)/linux
[ -f "$RUNNER" ] || { echo "no runner at $RUNNER: build esporga-runner or set RUNNER" >&2; exit 1; }
VER=$(python3 -c "import re;print(re.search(r\"VERSION = '([0-9.]+)'\", open('esporga_agent.py').read()).group(1))")
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/esporga"
cp esporga_agent.py "$tmp/esporga/"
cp "$RUNNER" "$tmp/esporga/esporga_runner"
"$STRIP" "$tmp/esporga/esporga_runner"
echo "$VER" > "$tmp/esporga/VERSION"
mkdir -p "$DIST"
tar -czf "$DIST/esporga-linux-$ARCH-$VER.tar.gz" -C "$tmp" esporga
cp install.sh "$DIST/install.sh"
ls -la "$DIST"
