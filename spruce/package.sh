#!/bin/bash
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
# Builds the spruce app package dist/spruce/esporga-spruce-aarch64-<ver>.tar.gz: one Esporga/ folder, no symlinks (FAT).
# It carries its own glibc, libstdc++ and CPython, so it does not depend on the device's.
# usage: package.sh    env: RUNNER (the aarch64 esporga_runner; by default build-aarch64/esporga_runner of
#                           ESPORGA_RUNNER_DIR or of the esporga-runner checkout beside this one),
#                           AARCH64_SYSROOT (/usr/aarch64-linux-gnu), PY_TGZ (python-build-standalone aarch64
#                           install_only tarball; downloaded when unset), CA_BUNDLE (/etc/ssl/certs/ca-certificates.crt),
#                           ESPORGA_DIST (./dist)
set -euo pipefail
cd "$(dirname "$0")"
PY_RELEASE=20261215
PY_VERSION=3.12.16
AGENT=../desktop/linux/esporga_agent.py
SYSROOT=${AARCH64_SYSROOT:-/usr/aarch64-linux-gnu}
CA_BUNDLE=${CA_BUNDLE:-/etc/ssl/certs/ca-certificates.crt}
if [ -z "${RUNNER:-}" ]; then
    for d in "${ESPORGA_RUNNER_DIR:-}" ../../runner ../../esporga-runner; do
        [ -n "$d" ] && [ -f "$d/build-aarch64/esporga_runner" ] && { RUNNER=$d/build-aarch64/esporga_runner; break; }
    done
fi
RUNNER=${RUNNER:-build-aarch64/esporga_runner}
[ -f "$RUNNER" ] || { echo "no runner at $RUNNER: build esporga-runner for aarch64 or set RUNNER" >&2; exit 1; }
DIST=$(mkdir -p "${ESPORGA_DIST:-dist}" && cd "${ESPORGA_DIST:-dist}" && pwd)/spruce
VER=$(python3 -c "import re;print(re.search(r\"VERSION = '([0-9.]+)'\", open('$AGENT').read()).group(1))")
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
E=$tmp/Esporga; mkdir -p $E/bin $E/lib $tmp/py
for l in ld-linux-aarch64.so.1 libBrokenLocale.so.1 libanl.so.1 libc.so.6 libc_malloc_debug.so.0 libdl.so.2 libgcc_s.so.1 \
         libm.so.6 libmvec.so.1 libnsl.so.1 libnss_compat.so.2 libnss_dns.so.2 libnss_files.so.2 libnss_hesiod.so.2 \
         libpthread.so.0 libresolv.so.2 librt.so.1 libstdc++.so.6 libthread_db.so.1 libutil.so.1; do
    cp -L "$SYSROOT/lib/$l" $E/lib/
done
cp "$RUNNER" $E/bin/esporga_runner && aarch64-linux-gnu-strip -s $E/bin/esporga_runner
if [ -z "${PY_TGZ:-}" ]; then
    PY_TGZ=$tmp/python.tar.gz
    curl -fsSL "https://github.com/astral-sh/python-build-standalone/releases/download/$PY_RELEASE/cpython-$PY_VERSION+$PY_RELEASE-aarch64-unknown-linux-gnu-install_only.tar.gz" -o "$PY_TGZ"
fi
tar -xzf "$PY_TGZ" -C $tmp/py
cp -rL $tmp/py/python $E/python
rm -rf $E/python/include $E/python/share $E/python/lib/pkgconfig \
       $E/python/lib/python3.12/{test,idlelib,tkinter,turtledemo,ensurepip,lib2to3,pydoc_data,unittest/test} \
       $E/python/lib/libtcl* $E/python/lib/libtk* $E/python/lib/tcl* $E/python/lib/tk* $E/python/lib/itcl* $E/python/lib/thread* 2>/dev/null || true
find $E/python -name __pycache__ -type d -prune -exec rm -rf {} +
rm -rf $E/python/lib/libpython* $E/python/lib/python3.12/site-packages/* $E/python/lib/python3.12/config-*
find $E/python/bin -type f ! -name python3 -delete
cp $AGENT runner.sh start.sh stop.sh status.sh launch.sh config.json agent.json icon.png $E/
mv $E/runner.sh $E/bin/runner.sh
cp python.sh $E/bin/python.sh
cp "$CA_BUNDLE" $E/cacert.pem
echo "$VER" > $E/VERSION
chmod +x $E/*.sh $E/bin/* $E/lib/ld-linux-aarch64.so.1
[ -z "$(find $E -type l)" ] || { echo "symlinks left" >&2; exit 1; }
mkdir -p $DIST
tar -czf $DIST/esporga-spruce-aarch64-$VER.tar.gz -C $tmp Esporga
cp install.sh $DIST/install.sh
du -sh $E | cut -f1; ls -la $DIST
