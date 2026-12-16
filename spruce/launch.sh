#!/bin/sh
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
. /mnt/SDCARD/spruce/scripts/helperFunctions.sh
APP=$(cd "$(dirname "$0")" && pwd)
start_pyui_message_writer "1"
if [ -f "$APP/data/agent.pid" ] && kill -0 "$(cat "$APP/data/agent.pid")" 2>/dev/null; then
    log_and_display_message "Esporga\nStopping"
    "$APP/stop.sh"
    log_and_display_message "Esporga\nOff"
else
    "$APP/start.sh"
    i=0
    while [ $i -lt 15 ] && ! grep -q '"code"\|"enrolled": true' "$APP/data/status.json" 2>/dev/null; do sleep 1; i=$((i + 1)); done
    CODE=$(sed -n 's/.*"code": "\([A-Z0-9]*\)".*/\1/p' "$APP/data/status.json" 2>/dev/null)
    NAME=$(sed -n 's/.*"name": "\([^"]*\)".*/\1/p' "$APP/data/status.json" 2>/dev/null)
    if [ -n "$CODE" ]; then
        log_and_display_message "Esporga\nCode $CODE"
        acknowledge
    else
        log_and_display_message "Esporga\nOn · $NAME"
    fi
fi
sleep 2
stop_pyui_message_writer
