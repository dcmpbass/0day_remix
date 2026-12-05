#!/bin/bash
# build_mac.sh v1.06 — rebuilds the SDK from scratch when sdk-patches/ changes (patch set ID in .patched). v1.05 — refuses any default.xex but the base release (SHA-256 check) and title update patches (default.xexp). v1.04 — an interrupted clone/patch step starts over (.patched marker). v1.03 — JOBS env var overrides the job count. v1.02 — builds the SDK first and asks for the game only then (so rexglue vfs dump can extract it). v1.01 — copies the SDL controller database (third_party/) next to the game. v1.00 — build the patched ReXGlue SDK and the game on an Intel Mac.
# Run from anywhere after `source ~/VulkanSDK/<version>/setup-env.sh`.
# Steps: clone ReXGlue at the pinned commit + apply sdk-patches/ -> build and install the SDK into sdk/
#        -> generate the recompiled code -> build the game into zeroday/out/build/mac-amd64/.
set -euo pipefail
: "${VULKAN_SDK:?Load the Vulkan SDK first: source ~/VulkanSDK/<version>/setup-env.sh}"
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SDK_COMMIT=f160828dc5e17be9bcb54c059794009bcaeb0514
SRC=$ROOT/rexglue-sdk
SDK=$ROOT/sdk
GAME=$ROOT/zeroday
JOBS=${JOBS:-$(sysctl -n hw.logicalcpu)}


# .patched holds the ID of the patch set the source tree was patched with, written only after every patch applied.
# A missing or different ID (an interrupted clone/patch step, or updated sdk-patches/) rebuilds the SDK from scratch.
patch_id=$(cat "$ROOT"/sdk-patches/*.diff | shasum -a 256 | cut -d' ' -f1)
if [ "$(cat "$SRC/.patched" 2>/dev/null)" != "$patch_id" ]; then
  rm -rf "$SRC" "$SDK"
  git clone https://github.com/rexglue/rexglue-sdk.git "$SRC"
  git -C "$SRC" checkout --quiet "$SDK_COMMIT"
  git -C "$SRC" submodule update --init --recursive
  for patch in "$ROOT"/sdk-patches/*.diff; do
    git -C "$SRC" apply "$patch"
  done
  echo "$patch_id" > "$SRC/.patched"
fi

if [ ! -x "$SDK/bin/rexglue" ]; then
  cmake -S "$SRC" -B "$SRC/out/build/mac-amd64" -G "Ninja Multi-Config" \
    -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_OSX_ARCHITECTURES=x86_64 \
    -DCMAKE_C_FLAGS=-march=x86-64-v3 -DCMAKE_CXX_FLAGS=-march=x86-64-v3 -DCMAKE_CXX_STANDARD=23 \
    -DCMAKE_CONFIGURATION_TYPES=Release -DREXGLUE_BUILD_TESTS=OFF -DBUILD_TESTING=OFF -DCMAKE_INSTALL_PREFIX="$SDK"
  cmake --build "$SRC/out/build/mac-amd64" --config Release -j "$JOBS" --target mspack
  cmake --build "$SRC/out/build/mac-amd64" --config Release -j "$JOBS"
  # Install without the block that registers the SDK in ~/.cmake/packages, so nothing outside this folder changes.
  python3 -I - "$SRC/out/build/mac-amd64" <<'PYINSTALL'
from pathlib import Path
import sys
build_dir = Path(sys.argv[1])
installer = (build_dir / "cmake_install.cmake").read_text()
start_marker = "# A relative prefix, as in cmake --install --prefix ../x"
end_marker = 'message(STATUS "  -> ${_reg_prefix}")'
if installer.count(start_marker) != 1 or installer.count(end_marker) != 1:
    sys.exit("Unexpected ReXGlue package registry install block")
start = installer.rfind("\n", 0, installer.index(start_marker)) + 1
end = installer.index(end_marker, start) + len(end_marker)
(build_dir / "cmake_install_local_sdk.cmake").write_text(installer[:start] + installer[end:])
PYINSTALL
  cmake -DCMAKE_INSTALL_PREFIX="$SDK" -DCMAKE_INSTALL_CONFIG_NAME=Release \
    -P "$SRC/out/build/mac-amd64/cmake_install_local_sdk.cmake"
  "$ROOT/scripts/fix_loader.sh" "$SDK/lib"
fi
"$SDK/bin/rexglue" --version
if [ ! -f "$ROOT/game/default.xex" ]; then
  echo "The SDK is ready. Now extract your own copy of the game into game/ so that game/default.xex exists:"
  echo "  \"$SDK/bin/rexglue\" vfs dump <your 584109B7 package> \"$ROOT/game\""
  echo "then run this script again."
  exit 1
fi
BASE_XEX_SHA256=920b962712e7cd17c271e6882b5b3768a32fdb230abdaf669ea7e2433db6d131
xex_sha256=$( (sha256sum "$ROOT/game/default.xex" 2>/dev/null || shasum -a 256 "$ROOT/game/default.xex") | cut -d' ' -f1)
if [ "$xex_sha256" != "$BASE_XEX_SHA256" ]; then
  echo "game/default.xex is not a supported version of 0 Day Attack on Earth (SHA-256 $xex_sha256)."
  echo "Only the original release is supported (SHA-256 $BASE_XEX_SHA256). Modified executables are not."
  echo "Extract default.xex again from your 584109B7 game package."
  exit 2
fi
if [ -e "$ROOT/game/default.xexp" ]; then
  echo "game/default.xexp is a title update (such as Title Update 2), which this port does not support yet."
  echo "Move it out of game/ and run this script again."
  exit 2
fi

cd "$GAME"
[ -f generated/default/sources.cmake ] || "$SDK/bin/rexglue" codegen zeroday_manifest.toml
cmake -S . -B out/build/mac-amd64 -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_COMPILER=clang \
  -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_OSX_ARCHITECTURES=x86_64 -DCMAKE_PREFIX_PATH="$SDK"
cmake --build out/build/mac-amd64 -j "$JOBS"
cp "$ROOT/third_party/sdl-gamecontrollerdb/gamecontrollerdb.txt" out/build/mac-amd64/
echo "Built $GAME/out/build/mac-amd64/zeroday. Double-click 'Play 0 Day.command' to play."
