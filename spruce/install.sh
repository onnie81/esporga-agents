#!/bin/sh
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
# Installs or updates the Esporga agent as a spruce app. Run on the device; re-run to update in place.
#   curl -fsSL <server>/spruce | sh                  (install or update)
#   curl -fsSL <server>/spruce | sh -s rom-folder    (choose the ROM folder again)
# The server puts its own address in place of @ESPORGA_SERVER@ when it serves this script; ESPORGA_SERVER overrides it.
set -e
SERVER=${ESPORGA_SERVER:-@ESPORGA_SERVER@}
SD=${ESPORGA_SD:-/mnt/SDCARD}
APP=$SD/App/Esporga
TMP=$SD/.esporga-install
CURL=$(command -v curl || echo "$SD/spruce/bin64/curl")

local_value() {
    sed -n "s/.*\"$2\": *\"\([^\"]*\)\".*/\1/p" "$1" 2>/dev/null || true
}

if [ "$SERVER" = "@ESPORGA""_SERVER@" ]; then
    SERVER=$(local_value "$APP/data/local.json" server)
    if [ -z "$SERVER" ]; then
        [ -r /dev/tty ] || { echo "no server: run again with ESPORGA_SERVER=<url>" >&2; exit 1; }
        printf 'Esporga server URL: ' > /dev/tty
        read -r SERVER < /dev/tty
    fi
fi
case "$SERVER" in http://*|https://*) ;; *) echo "not a URL: $SERVER" >&2; exit 1 ;; esac
SERVER=${SERVER%/}

ROMS=$(local_value "$APP/data/local.json" rom_store)
if [ "${1:-}" = rom-folder ] || [ -z "$ROMS" ]; then
    DEF=${ROMS:-$SD/Roms/3DS}
    if [ -n "${ESPORGA_ROMS:-}" ]; then
        ROMS=$ESPORGA_ROMS
    elif [ -r /dev/tty ]; then
        printf 'Folder for the ROMs Esporga downloads [%s]: ' "$DEF" > /dev/tty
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

rm -rf "$TMP"
mkdir -p "$TMP"
"$CURL" -fsSL "$SERVER/spruce/latest-${ESPORGA_ARCH:-$(uname -m)}" -o "$TMP/pkg.tar.gz"
tar -xzf "$TMP/pkg.tar.gz" -C "$TMP"
rm -f "$TMP/pkg.tar.gz"
[ -f "$TMP/Esporga/esporga_agent.py" ] || { echo "bad package" >&2; exit 1; }
[ -x "$APP/stop.sh" ] && "$APP/stop.sh"
if [ -d "$APP" ]; then
    [ -d "$APP/data" ] && mv "$APP/data" "$TMP/Esporga/data"
    mv "$APP" "$TMP/old"
fi
mv "$TMP/Esporga" "$APP"
rm -rf "$TMP"
mkdir -p "$APP/data"
esc() { printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'; }
printf '{"server": "%s", "rom_store": "%s"}\n' "$(esc "$SERVER")" "$(esc "$ROMS")" > "$APP/data/local.json"
echo "ROM folder $ROMS ($(df -k "$ROMS" | tail -1 | awk '{printf "%.1f", $(NF-2) / 1048576}') GiB free)"
"$APP/start.sh"
echo "esporga agent $(cat "$APP/VERSION") installed in $APP"
i=0
while [ $i -lt 30 ] && ! grep -q '"code"\|"enrolled": true' "$APP/data/status.json" 2>/dev/null; do sleep 1; i=$((i + 1)); done
"$APP/status.sh"
