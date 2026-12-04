#!/bin/bash
# play.sh v1.01 — add ZERODAY_TEXTURE_DUMP=1 and ZERODAY_HD=1 texture pack flags. v1.00 — launch 0 Day Attack on Earth on Linux. Full-game license (the SDK default runs XBLA titles as the trial)
#   and 60 fps gameplay (3 vblanks per frame at 180 Hz; the game logic is delta-time, so speed is unchanged).
#   Saves go to run/user, logs to run/logs. ZERODAY_FULLSCREEN=1 starts fullscreen.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$HERE/run/user" "$HERE/run/cache" "$HERE/run/logs"
EXTRA_ARGS=()
if [ "${ZERODAY_TEXTURE_DUMP:-0}" = 1 ]; then
  EXTRA_ARGS+=(--gpu.xenos.texture_dump=true --gpu.xenos.texture_dump_dir="$HERE/run/texture_dump")
fi
if [ "${ZERODAY_HD:-0}" = 1 ]; then
  if [ -d "$HERE/run/hd-pack" ]; then
    EXTRA_ARGS+=(--gpu.xenos.texture_replace_dir="$HERE/run/hd-pack")
  else
    echo "ZERODAY_HD=1: $HERE/run/hd-pack not found; starting without HD textures." >&2
  fi
fi
cd "$HERE/zeroday/out/build/linux-amd64" || { echo "Not built yet: run scripts/build_linux.sh first" >&2; exit 1; }
exec ./zeroday \
  --game_data_root="$HERE/game" \
  --user_data_root="$HERE/run/user" \
  --cache_root="$HERE/run/cache" \
  --ui.fullscreen="$([ "${ZERODAY_FULLSCREEN:-0}" = 1 ] && echo true || echo false)" \
  --ui.window_width=1280 --ui.window_height=720 \
  --gpu.xenos.allow_invalid_fetch_constants=true --kernel.license_mask=1 --gpu.vblank_rate=180 \
  --log.level=info --log_file="$HERE/run/logs/play-$(date +%Y%m%d-%H%M%S).log" \
  ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"} \
  "$@"
