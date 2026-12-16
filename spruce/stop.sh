#!/bin/sh
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
APP=$(cd "$(dirname "$0")" && pwd)
PIDF="$APP/data/agent.pid"
[ -f "$PIDF" ] || exit 0
PID=$(cat "$PIDF")
kill -TERM "$PID" 2>/dev/null
i=0
while kill -0 "$PID" 2>/dev/null && [ $i -lt 60 ]; do sleep 1; i=$((i + 1)); done
kill -KILL "$PID" 2>/dev/null
pkill -KILL -f "$APP/bin/esporga_runner" 2>/dev/null
rm -f "$PIDF"
