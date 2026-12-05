#!/bin/bash
# build_linux.sh v1.04 — rebuilds the SDK from scratch when sdk-patches/ changes (patch set ID in .patched). v1.03 — refuses any default.xex but the base release (SHA-256 check) and title update patches (default.xexp). v1.02 — an interrupted clone/patch step starts over (.patched marker). v1.01 — builds the SDK first and asks for the game only then (so rexglue vfs dump can extract it). v1.00 — build the patched ReXGlue SDK and 0 Day Attack on Earth on Linux (x86_64).
# Clang 20+, lld 20.x (lld 21+ breaks C++ exception unwinding in this SDK),
# CMake 3.25+, Ninja, Python 3, pkg-config, git, and the X11/Wayland/Vulkan/audio dev packages.
# Overrides: CC, CXX, REX_LLD, JOBS (defaults to nproc), CFLAGS, CXXFLAGS, LDFLAGS.
# Steps: clone ReXGlue at the pinned commit + apply sdk-patches/ -> build and install the SDK into sdk/
#        -> generate the recompiled code -> build the game into zeroday/out/build/linux-amd64/.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
SDK_COMMIT=f160828dc5e17be9bcb54c059794009bcaeb0514
SRC=$ROOT/rexglue-sdk
SDK=$ROOT/sdk
GAME=$ROOT/zeroday
JOBS="${JOBS:-$(nproc)}"


for tool in git cmake ninja python3 pkg-config; do
  command -v "$tool" >/dev/null 2>&1 || { echo "missing required tool: $tool" >&2; exit 1; }
done

abs_exe() {
  local resolved
  resolved=$(command -v "$1" 2>/dev/null) || return 1
  printf '%s/%s\n' "$(cd "$(dirname "$resolved")" && pwd)" "$(basename "$resolved")"
}

clang_major() {
  local ver
  ver=$("$1" --version 2>/dev/null | head -n 1 || true)
  if [[ "$ver" =~ clang[[:space:]]+version[[:space:]]+([0-9]+)\. ]]; then
    printf '%s\n' "${BASH_REMATCH[1]}"
    return 0
  fi
  return 1
}

# Resolve Clang C/C++ compilers (need Clang 20+).
if [ -z "${CC:-}" ] && [ -z "${CXX:-}" ]; then
  for pair in "clang-20:clang++-20" "clang:clang++" "clang-21:clang++-21" "clang-22:clang++-22"; do
    c_cand=${pair%%:*}
    cxx_cand=${pair##*:}
    if command -v "$c_cand" >/dev/null 2>&1 && command -v "$cxx_cand" >/dev/null 2>&1; then
      maj=$(clang_major "$cxx_cand" || echo 0)
      if [ "$maj" -ge 20 ]; then
        CC=$c_cand
        CXX=$cxx_cand
        break
      fi
    fi
  done
elif [ -n "${CC:-}" ] && [ -z "${CXX:-}" ]; then
  CXX="${CC/clang/clang++}"
elif [ -z "${CC:-}" ] && [ -n "${CXX:-}" ]; then
  CC="${CXX/clang++/clang}"
fi

if [ -z "${CC:-}" ] || [ -z "${CXX:-}" ]; then
  echo "error: Clang 20+ not found. Install clang-20 (or newer) or set CC and CXX." >&2
  exit 1
fi
CC=$(abs_exe "$CC") || { echo "error: CC not executable: $CC" >&2; exit 1; }
CXX=$(abs_exe "$CXX") || { echo "error: CXX not executable: $CXX" >&2; exit 1; }

CC_VER=$("$CC" --version 2>&1 | head -n 1 || true)
CXX_VER=$("$CXX" --version 2>&1 | head -n 1 || true)
CC_MAJ=$(clang_major "$CC" || echo 0)
CXX_MAJ=$(clang_major "$CXX" || echo 0)
if [ "$CC_MAJ" -lt 20 ] || [ "$CXX_MAJ" -lt 20 ]; then
  echo "error: ReXGlue requires Clang 20 or newer." >&2
  echo "  CC:  $CC ($CC_VER)" >&2
  echo "  CXX: $CXX ($CXX_VER)" >&2
  echo "Install clang-20 (or newer) or override with CC and CXX." >&2
  exit 1
fi

# Resolve lld linker (must be lld 20.x; lld 21+ breaks C++ exception unwinding with -mcmodel=large).
LLD=""
if [ -n "${REX_LLD:-}" ]; then
  LLD=$(abs_exe "$REX_LLD") || { echo "error: REX_LLD not found or not executable: $REX_LLD" >&2; exit 1; }
else
  for cand in ld.lld-20 ld.lld ld.lld-21; do
    if command -v "$cand" >/dev/null 2>&1; then
      LLD=$(abs_exe "$cand")
      break
    fi
  done
fi

if [ -z "$LLD" ]; then
  echo "error: lld 20 not found. Install lld-20 (e.g. sudo apt install lld-20) or set REX_LLD=/path/to/ld.lld-20." >&2
  exit 1
fi

LLD_VER=$("$LLD" --version 2>&1 | head -n 1 || true)
LLD_MAJ=0
if [[ "$LLD_VER" =~ LLD[[:space:]]+([0-9]+)\. ]]; then
  LLD_MAJ="${BASH_REMATCH[1]}"
fi
if [ "$LLD_MAJ" -ne 20 ]; then
  if [ "$LLD_MAJ" -ge 21 ]; then
    echo "error: lld 20.x is required, but found lld $LLD_MAJ ($LLD: $LLD_VER)." >&2
    echo "lld 21+ breaks C++ exception unwinding (.eh_frame_hdr sorting) in this SDK." >&2
  else
    echo "error: lld 20.x is required, but found: $LLD ($LLD_VER)." >&2
  fi
  echo "Install lld-20 or set REX_LLD=/path/to/ld.lld-20." >&2
  exit 1
fi

echo "Using CC:  $CC ($CC_VER)"
echo "Using CXX: $CXX ($CXX_VER)"
echo "Using LLD: $LLD ($LLD_VER)"
echo "Jobs:      $JOBS"

C_FLAGS="-march=x86-64-v2${CFLAGS:+ $CFLAGS}"
CXX_FLAGS="-march=x86-64-v2${CXXFLAGS:+ $CXXFLAGS}"
LD_FLAGS="-fuse-ld=$LLD${LDFLAGS:+ $LDFLAGS}"

# .patched holds the ID of the patch set the source tree was patched with, written only after every patch applied.
# A missing or different ID (an interrupted clone/patch step, or updated sdk-patches/) rebuilds the SDK from scratch.
patch_id=$(cat "$ROOT"/sdk-patches/*.diff | sha256sum | cut -d' ' -f1)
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
  cmake -S "$SRC" -B "$SRC/out/build/linux-amd64" -G "Ninja Multi-Config" \
    -DCMAKE_C_COMPILER="$CC" -DCMAKE_CXX_COMPILER="$CXX" \
    -DCMAKE_C_FLAGS="$C_FLAGS" -DCMAKE_CXX_FLAGS="$CXX_FLAGS" -DCMAKE_CXX_STANDARD=23 \
    -DCMAKE_EXE_LINKER_FLAGS="$LD_FLAGS" -DCMAKE_SHARED_LINKER_FLAGS="$LD_FLAGS" \
    -DCMAKE_MODULE_LINKER_FLAGS="$LD_FLAGS" -DREXGLUE_LLD="$LLD" \
    -DCMAKE_CONFIGURATION_TYPES=Release -DREXGLUE_BUILD_TESTS=OFF -DBUILD_TESTING=OFF \
    -DCMAKE_INSTALL_PREFIX="$SDK"
  cmake --build "$SRC/out/build/linux-amd64" --config Release -j "$JOBS" --target mspack
  cmake --build "$SRC/out/build/linux-amd64" --config Release -j "$JOBS"
  # Install without the block that registers the SDK in ~/.cmake/packages, so nothing outside this folder changes.
  python3 -I - "$SRC/out/build/linux-amd64" <<'PYINSTALL'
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
    -P "$SRC/out/build/linux-amd64/cmake_install_local_sdk.cmake"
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
cmake -S . -B out/build/linux-amd64 -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_CXX_COMPILER="$CXX" \
  -DCMAKE_EXE_LINKER_FLAGS="$LD_FLAGS" -DCMAKE_SHARED_LINKER_FLAGS="$LD_FLAGS" \
  -DCMAKE_MODULE_LINKER_FLAGS="$LD_FLAGS" -DREXGLUE_LLD="$LLD" \
  -DCMAKE_PREFIX_PATH="$SDK"
cmake --build out/build/linux-amd64 -j "$JOBS"
cp "$ROOT/third_party/sdl-gamecontrollerdb/gamecontrollerdb.txt" out/build/linux-amd64/
echo "Built $GAME/out/build/linux-amd64/zeroday. Run ./play.sh to play."
