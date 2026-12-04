#!/bin/bash
# setup.sh v1.01 — installs PySide6-Essentials only (the full PySide6 adds a 1 GB web engine the app never uses). v1.00 — Launch the 0 Day Attack on Earth setup GUI on Linux.
# Finds Python 3.10+, creates .venv-setup/ with PySide6 on first run, and runs setup/zeroday_setup.py.
# Flags: --no-launch creates/updates .venv-setup/ and exits without opening the GUI.
# Any other arguments (such as --dry-run) are passed through to setup/zeroday_setup.py.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
VENV="$HERE/.venv-setup"
NO_LAUNCH=0
PASS_ARGS=()

for arg in "$@"; do
  if [ "$arg" = "--no-launch" ]; then
    NO_LAUNCH=1
  else
    PASS_ARGS+=("$arg")
  fi
done

find_python() {
  local cand
  for cand in python3 python3.14 python3.13 python3.12 python3.11 python3.10; do
    if command -v "$cand" >/dev/null 2>&1; then
      if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
        command -v "$cand"
        return 0
      fi
    fi
  done
  return 1
}

if [ ! -x "$VENV/bin/python" ]; then
  PYTHON="$(find_python || true)"
  if [ -z "$PYTHON" ]; then
    echo "Error: Python 3.10 or newer is required to run the setup app." >&2
    echo "Install it first (e.g. sudo apt install python3 python3-venv) and try again." >&2
    exit 1
  fi
  echo "Creating Python environment in $VENV (one-time setup)..."
  if ! "$PYTHON" -m venv "$VENV"; then
    rm -rf "$VENV"
    echo "Error: failed to create the virtual environment." >&2
    echo "On Debian/Ubuntu, install python3-venv (sudo apt install python3-venv) and try again." >&2
    exit 1
  fi
fi

if ! "$VENV/bin/python" -c "import PySide6" >/dev/null 2>&1; then
  echo "Installing PySide6 into $VENV (about 150 MB on disk, one time only)..."
  "$VENV/bin/python" -m pip install --upgrade pip >/dev/null 2>&1 || true
  "$VENV/bin/python" -m pip install "PySide6-Essentials>=6.6,<7"
fi

if [ "$NO_LAUNCH" -eq 1 ]; then
  echo "Setup environment is ready at $VENV."
  exit 0
fi

exec "$VENV/bin/python" "$HERE/setup/zeroday_setup.py" ${PASS_ARGS[@]+"${PASS_ARGS[@]}"}
