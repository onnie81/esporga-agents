#!/bin/bash
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
# Installs or updates the Esporga agent for the current user (no root). Re-run to update in place.
# Usage: curl -fsSL <server>/linux | bash                (install or update)
#        curl -fsSL <server>/linux | bash -s rom-folder     (choose the ROM folder again)
#        curl -fsSL <server>/linux | bash -s uninstall
# The server puts its own address in place of @ESPORGA_SERVER@ when it serves this script; ESPORGA_SERVER overrides it.
set -euo pipefail

SERVER=${ESPORGA_SERVER:-@ESPORGA_SERVER@}
CONFIG=${XDG_CONFIG_HOME:-$HOME/.config}/esporga/agent.json
DATA=${XDG_DATA_HOME:-$HOME/.local/share}/esporga
APP=$DATA/app
UNIT_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
UNIT=$UNIT_DIR/esporga-agent.service

if [ "${1:-}" = uninstall ]; then
    systemctl --user disable --now esporga-agent.service 2>/dev/null || true
    rm -f "$UNIT"
    systemctl --user daemon-reload
    rm -rf "$DATA"
    echo "esporga agent removed"
    exit 0
fi

command -v python3 >/dev/null || { echo "python3 not found" >&2; exit 1; }
if [ "$SERVER" = "@ESPORGA""_SERVER@" ]; then
    [ -r /dev/tty ] || { echo "no server: run again with ESPORGA_SERVER=<url>" >&2; exit 1; }
    printf 'Esporga server URL: ' > /dev/tty
    read -r SERVER < /dev/tty
fi
case "$SERVER" in http://*|https://*) ;; *) echo "not a URL: $SERVER" >&2; exit 1 ;; esac
SERVER=${SERVER%/}
python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || { echo "python3 3.8 or newer needed" >&2; exit 1; }
python3 -c 'import ctypes; ctypes.CDLL("libvulkan.so.1")' 2>/dev/null || { echo "libvulkan.so.1 not found (Vulkan loader)" >&2; exit 1; }

arch=$(uname -m)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsSL "$SERVER/linux/latest-$arch" -o "$tmp/pkg.tar.gz" || { echo "no package for $arch" >&2; exit 1; }
mkdir "$tmp/x"
tar -xzf "$tmp/pkg.tar.gz" -C "$tmp/x"
[ -x "$tmp/x/esporga/esporga_runner" ] && [ -f "$tmp/x/esporga/esporga_agent.py" ] || { echo "bad package" >&2; exit 1; }

mkdir -p "$DATA" "$UNIT_DIR" "$(dirname "$CONFIG")"
ROMS=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("rom_store", ""))' "$DATA/local.json" 2>/dev/null || true)
if [ "${1:-}" = rom-folder ] || [ -z "$ROMS" ]; then
    DEF=${ROMS:-$HOME/ROMs}
    if [ -n "${ESPORGA_ROMS:-}" ]; then
        ROMS=$ESPORGA_ROMS
    elif [ -r /dev/tty ]; then
        printf 'Folder for the ROMs the server sends [%s]: ' "$DEF" > /dev/tty
        read -r ROMS < /dev/tty || ROMS=
        ROMS=${ROMS:-$DEF}
    else
        echo "no terminal to ask for the ROM folder: run again with ESPORGA_ROMS=<folder>" >&2
        exit 1
    fi
fi
case "$ROMS" in /*) ;; *) echo "the ROM folder must be an absolute path: $ROMS" >&2; exit 1 ;; esac
mkdir -p "$ROMS"
touch "$ROMS/.esporga-write-test" && rm -f "$ROMS/.esporga-write-test" || { echo "cannot write to $ROMS" >&2; exit 1; }
python3 - "$CONFIG" "$SERVER" "$DATA/local.json" "$ROMS" <<'PY2'
import json, sys
config, server, local, roms = sys.argv[1:5]
for path, key, value in ((config, 'server', server), (local, 'rom_store', roms)):
    try:
        cfg = json.load(open(path))
    except (OSError, ValueError):
        cfg = {}
    cfg[key] = value
    json.dump(cfg, open(path, 'w'), indent=2)
PY2
rm -rf "$APP.new" "$APP.old"
mv "$tmp/x/esporga" "$APP.new"
[ -d "$APP" ] && mv "$APP" "$APP.old"
mv "$APP.new" "$APP"
rm -rf "$APP.old"

cat > "$UNIT" <<EOF
[Unit]
Description=Esporga agent
After=network-online.target

[Service]
ExecStart=/usr/bin/env python3 $APP/esporga_agent.py
Restart=always
RestartSec=15
KillMode=mixed
TimeoutStopSec=60

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable esporga-agent.service >/dev/null 2>&1
systemctl --user restart esporga-agent.service

echo "esporga agent $(cat "$APP/VERSION") installed in $APP"
echo "ROM folder $ROMS ($(df -k "$ROMS" | tail -1 | awk '{printf "%.1f", $(NF-2) / 1048576}') GiB free)"
rm -f "$DATA/status.json"
for _ in $(seq 30); do
    sleep 1
    [ -f "$DATA/status.json" ] || continue
    if python3 -c 'import json,sys; s=json.load(open(sys.argv[1])); sys.exit(not (s.get("enrolled") or s.get("code")))' "$DATA/status.json" 2>/dev/null; then
        break
    fi
done
python3 "$APP/esporga_agent.py" status
