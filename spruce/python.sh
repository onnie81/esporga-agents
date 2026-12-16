#!/bin/sh
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
D=$(cd "$(dirname "$0")/.." && pwd)
PYTHONHOME="$D/python" exec $ESPORGA_EXEC_PREFIX "$D/lib/ld-linux-aarch64.so.1" --library-path "$D/lib" "$D/python/bin/python3" "$@"
