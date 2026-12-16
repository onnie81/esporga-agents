#!/bin/bash
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
# Builds esporga_runner for Android and the agent APK into dist/.
# usage: build.sh [debug|release]
# env: ANDROID_HOME (the Android SDK), ANDROID_NDK ($ANDROID_HOME/ndk/28.0.13004108), JAVA_HOME (JDK 17 or newer),
#      ESPORGA_RUNNER_DIR (an esporga-runner checkout; by default the one beside this repo), ABIS (arm64-v8a),
#      VERSION_NAME (0.1.0), VERSION_CODE (1), SERVER_URL (the server the agent starts with; empty: chosen on the device),
#      CLEARTEXT (false: http:// servers need true)
# release: ESPORGA_KEYSTORE (keystore path), ESPORGA_KEY_ALIAS (esporga); the passwords are asked for when
#      ESPORGA_KEYSTORE_PASSWORD and ESPORGA_KEY_PASSWORD are not set.
set -euo pipefail
cd "$(dirname "$0")"
TYPE=${1:-debug}
case "$TYPE" in debug|release) ;; *) echo "usage: build.sh [debug|release]" >&2; exit 2 ;; esac
: "${ANDROID_HOME:?set ANDROID_HOME to the Android SDK}"
NDK=${ANDROID_NDK:-$ANDROID_HOME/ndk/28.0.13004108}
[ -f "$NDK/build/cmake/android.toolchain.cmake" ] || { echo "no NDK at $NDK: set ANDROID_NDK" >&2; exit 1; }
ABIS=${ABIS:-arm64-v8a}
VER=${VERSION_NAME:-0.1.0}
CODE=${VERSION_CODE:-1}

RUNNER_DIR=${ESPORGA_RUNNER_DIR:-}
if [ -z "$RUNNER_DIR" ]; then
    for d in ../../runner ../../esporga-runner; do
        [ -f "$d/src/esporga_runner.cpp" ] && { RUNNER_DIR=$d; break; }
    done
fi
[ -f "${RUNNER_DIR:-.}/src/esporga_runner.cpp" ] || { echo "no esporga-runner checkout: set ESPORGA_RUNNER_DIR" >&2; exit 1; }

if [ "$TYPE" = release ]; then
    : "${ESPORGA_KEYSTORE:?a release build needs ESPORGA_KEYSTORE, the path to your keystore}"
    if [ -z "${ESPORGA_KEYSTORE_PASSWORD:-}" ]; then
        read -r -s -p "Keystore password: " ESPORGA_KEYSTORE_PASSWORD; echo
    fi
    if [ -z "${ESPORGA_KEY_PASSWORD:-}" ]; then
        read -r -s -p "Key password (empty: same as the keystore): " ESPORGA_KEY_PASSWORD; echo
        ESPORGA_KEY_PASSWORD=${ESPORGA_KEY_PASSWORD:-$ESPORGA_KEYSTORE_PASSWORD}
    fi
    export ESPORGA_KEYSTORE=$(cd "$(dirname "$ESPORGA_KEYSTORE")" && pwd)/$(basename "$ESPORGA_KEYSTORE")
    export ESPORGA_KEYSTORE_PASSWORD ESPORGA_KEY_PASSWORD
else
    unset ESPORGA_KEYSTORE
fi

STRIP=$(ls "$NDK"/toolchains/llvm/prebuilt/*/bin/llvm-strip | head -1)
for ABI in ${ABIS//,/ }; do
    BD=build/runner-$ABI
    cmake -S "$RUNNER_DIR" -B "$BD" -G Ninja -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_TOOLCHAIN_FILE="$NDK/build/cmake/android.toolchain.cmake" -DANDROID_ABI="$ABI" \
        -DANDROID_PLATFORM=android-29 -DANDROID_STL=c++_static > /dev/null
    cmake --build "$BD" > /dev/null
    J=app/src/main/jniLibs/$ABI
    rm -rf "$J"; mkdir -p "$J"
    for f in "$BD/libesporga_runner.so" $(ls "$BD"/adrenotools/src/hook/*.so 2>/dev/null); do
        "$STRIP" -s -o "$J/$(basename "$f")" "$f"
    done
done

TASK=assemble${TYPE^}
./gradlew --no-daemon -q "$TASK" -PagentVersionName="$VER" -PagentVersionCode="$CODE" -PserverUrl="${SERVER_URL:-}" \
    -Pabis="$ABIS" -Pcleartext="${CLEARTEXT:-false}"
mkdir -p dist
if [ "$TYPE" = release ]; then
    APK=app/build/outputs/apk/release/app-release.apk
    OUT=dist/esporga-agent-$VER.apk
else
    APK=app/build/outputs/apk/debug/app-debug.apk
    OUT=dist/esporga-agent-$VER-debug.apk
fi
cp "$APK" "$OUT"
ls -la "$OUT"
