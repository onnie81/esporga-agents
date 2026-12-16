#!/bin/sh
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
D=$(cd "$(dirname "$0")/.." && pwd)
SYS=${ESPORGA_SYSLIB:-/usr/lib:/lib:/usr/lib/aarch64-linux-gnu:/lib/aarch64-linux-gnu}
exec $ESPORGA_EXEC_PREFIX "$D/lib/ld-linux-aarch64.so.1" --library-path "$D/lib:$SYS${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" "$D/bin/esporga_runner" "$@"
