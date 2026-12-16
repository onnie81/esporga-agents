#!/bin/sh
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
APP=$(cd "$(dirname "$0")" && pwd)
ESPORGA_DATA="$APP/data" "$APP/bin/python.sh" "$APP/esporga_agent.py" status
