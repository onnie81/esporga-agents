#!/bin/sh
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
APP=$(cd "$(dirname "$0")" && pwd)
export ESPORGA_DATA="$APP/data" ESPORGA_CONFIG="$APP/agent.json" SSL_CERT_FILE="$APP/cacert.pem"
mkdir -p "$ESPORGA_DATA"
if [ -f "$ESPORGA_DATA/agent.pid" ] && kill -0 "$(cat "$ESPORGA_DATA/agent.pid")" 2>/dev/null; then exit 0; fi
[ -f "$ESPORGA_DATA/agent.log" ] && [ "$(wc -c < "$ESPORGA_DATA/agent.log")" -gt 1000000 ] && mv "$ESPORGA_DATA/agent.log" "$ESPORGA_DATA/agent.log.1"
rm -f "$ESPORGA_DATA/status.json"
SETSID=$(command -v setsid || true)
$SETSID "$APP/bin/python.sh" "$APP/esporga_agent.py" >> "$ESPORGA_DATA/agent.log" 2>&1 < /dev/null &
echo $! > "$ESPORGA_DATA/agent.pid"
