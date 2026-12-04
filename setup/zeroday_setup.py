#!/usr/bin/env python3
# zeroday_setup.py v1.02 — add optional HD textures step (collect, build .venv-hd & upscale, use pack) and dry-run stand-ins. v1.01 — progress weights match real build times (SDK ~80%). v1.00 — One-click setup GUI for 0 Day Attack on Earth (Intel macOS and Linux x86_64).
from __future__ import annotations

import argparse
import atexit
from collections import deque
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile

from PySide6.QtCore import QEvent, QProcess, QProcessEnvironment, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

# Destination folder for extracted map packs (relative to repo root).
MAP_PACK_DEST_REL = Path("run/user/0000000000000000/584109B7/00000002")
TEXTURE_DUMP_REL = Path("run/texture_dump")
HD_PACK_REL = Path("run/hd-pack")
HD_VENV_REL = Path(".venv-hd")
HD_DRYRUN_SEED_FILES = (
    "584109B7_256x256_FMT_DXT1_0000000000000001.dds",
    "584109B7_256x256_FMT_DXT5_0000000000000002.dds",
    "584109B7_512x512_FMT_8_8_8_8_0000000000000003.dds",
)

SDK_READY_MARKER = "The SDK is ready."

LINUX_APT_COMMAND = (
    "sudo apt install git cmake ninja-build python3 pkg-config clang-20 lld-20 g++ \\\n"
    "  libx11-xcb-dev libx11-dev libxext-dev libxcursor-dev libxfixes-dev libxi-dev libxrandr-dev libxss-dev libxtst-dev \\\n"
    "  libwayland-dev libwayland-bin wayland-protocols libxkbcommon-dev libdecor-0-dev \\\n"
    "  libasound2-dev libpulse-dev libpipewire-0.3-dev libudev-dev libdbus-1-dev libvulkan1"
)

NINJA_PROGRESS_RE = re.compile(r"\[(\d+)/(\d+)\]")
CMAKE_VER_RE = re.compile(r"cmake version (\d+)\.(\d+)(?:\.(\d+))?")
CLANG_VER_RE = re.compile(r"clang\s+version\s+(\d+)\.")
LLD_VER_RE = re.compile(r"LLD\s+(\d+)\.")


@dataclass
class RequirementItem:
    name: str
    ok: bool
    detail: str
    hint: str = ""


@dataclass
class BuildPhase:
    kind: str  # "pass1", "extract_game", "pass2", "extract_pack", "hd_venv", "hd_pip", "hd_upscale"
    label: str
    program: str
    args: list[str]
    weight: float
    pack_path: Path | None = None


def _count_dds(folder: Path) -> int:
    if not folder.is_dir():
        return 0
    return sum(1 for p in folder.glob("*.dds") if p.is_file())


def _texture_count_text(count: int) -> str:
    return f"{count} {'texture' if count == 1 else 'textures'}"


def _python_major_minor(exe: str) -> tuple[int, int] | None:
    base_py = getattr(sys, "_base_executable", None)
    if exe in (sys.executable, base_py):
        return (sys.version_info.major, sys.version_info.minor)
    rc, line = _run_first_line(
        [exe, "-c", "import sys; print(sys.version_info[0], sys.version_info[1])"]
    )
    if rc != 0:
        return None
    parts = line.split()
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        return (int(parts[0]), int(parts[1]))
    return None


def check_hd_python_compat(
    is_mac: bool,
    machine: str,
    version: tuple[int, int] | None,
) -> tuple[bool, str]:
    if is_mac and machine == "x86_64" and version is not None and version > (3, 12):
        return (
            False,
            f"Intel macOS needs Python 3.12 or older for PyTorch 2.2 (found Python {version[0]}.{version[1]}).",
        )
    return True, ""


def _run_first_line(cmd: list[str], timeout: float = 5.0) -> tuple[int, str]:
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
        first = res.stdout.splitlines()[0].strip() if res.stdout.strip() else ""
        return res.returncode, first
    except (OSError, subprocess.SubprocessError):
        return -1, ""


def _abs_exe(name_or_path: str) -> str | None:
    resolved = shutil.which(name_or_path)
    if not resolved:
        return None
    p = Path(resolved)
    return str(p.parent.resolve() / p.name)


def _clang_major(exe: str) -> int:
    rc, line = _run_first_line([exe, "--version"])
    if rc != 0:
        return 0
    m = CLANG_VER_RE.search(line)
    return int(m.group(1)) if m else 0


def _version_sort_key(text: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", text)]
    return tuple(nums) if nums else (0,)


def find_vulkan_setup_env(custom_dir: Path | None = None) -> Path | None:
    if custom_dir is not None:
        direct = custom_dir / "setup-env.sh"
        if direct.is_file():
            return direct
        if custom_dir.is_dir():
            matches = sorted(
                custom_dir.glob("*/setup-env.sh"),
                key=lambda p: _version_sort_key(p.parent.name),
                reverse=True,
            )
            if matches:
                return matches[0]
        return None

    base = Path.home() / "VulkanSDK"
    if not base.is_dir():
        return None
    matches = sorted(
        base.glob("*/setup-env.sh"),
        key=lambda p: _version_sort_key(p.parent.name),
        reverse=True,
    )
    return matches[0] if matches else None


def check_requirements(
    is_mac: bool,
    vulkan_override: Path | None = None,
) -> tuple[list[RequirementItem], Path | None]:
    items: list[RequirementItem] = []
    vulkan_env: Path | None = None

    # Common tools: git, cmake (3.25+), ninja, python3
    git_exe = shutil.which("git")
    if git_exe:
        _, ver = _run_first_line([git_exe, "--version"])
        items.append(RequirementItem("git", True, ver or git_exe))
    else:
        hint = "Run: xcode-select --install" if is_mac else "Install git (see apt command below)."
        items.append(RequirementItem("git", False, "Not found", hint))

    cmake_exe = shutil.which("cmake")
    if cmake_exe:
        _, ver = _run_first_line([cmake_exe, "--version"])
        m = CMAKE_VER_RE.search(ver)
        if m and (int(m.group(1)), int(m.group(2))) >= (3, 25):
            items.append(RequirementItem("cmake (3.25+)", True, ver))
        else:
            hint = "Run: brew install cmake" if is_mac else "Install CMake 3.25+ (see apt command below)."
            items.append(RequirementItem("cmake (3.25+)", False, ver or "Too old", hint))
    else:
        hint = "Run: brew install cmake" if is_mac else "Install CMake 3.25+ (see apt command below)."
        items.append(RequirementItem("cmake (3.25+)", False, "Not found", hint))

    ninja_exe = shutil.which("ninja")
    if ninja_exe:
        _, ver = _run_first_line([ninja_exe, "--version"])
        items.append(RequirementItem("ninja", True, f"ninja {ver}" if ver else ninja_exe))
    else:
        hint = "Run: brew install ninja" if is_mac else "Install ninja-build (see apt command below)."
        items.append(RequirementItem("ninja", False, "Not found", hint))

    py_exe = shutil.which("python3")
    if py_exe:
        _, ver = _run_first_line([py_exe, "--version"])
        items.append(RequirementItem("python3", True, ver or py_exe))
    else:
        hint = "Install Python 3 from python.org or brew install python." if is_mac else "Install python3 (see apt command below)."
        items.append(RequirementItem("python3", False, "Not found", hint))

    if is_mac:
        rc, xcode_path = _run_first_line(["xcode-select", "-p"])
        if rc == 0 and xcode_path and Path(xcode_path).is_dir():
            items.append(RequirementItem("Xcode Command Line Tools", True, xcode_path))
        else:
            items.append(
                RequirementItem(
                    "Xcode Command Line Tools",
                    False,
                    "Not installed",
                    "Run: xcode-select --install",
                )
            )

        vulkan_env = find_vulkan_setup_env(vulkan_override)
        if vulkan_env is not None:
            items.append(RequirementItem("Vulkan SDK", True, str(vulkan_env.parent)))
        else:
            items.append(
                RequirementItem(
                    "Vulkan SDK",
                    False,
                    "Not found in ~/VulkanSDK",
                    "Install from vulkan.lunarg.com or click Locate Vulkan SDK.",
                )
            )

        arch = platform.machine()
        if arch == "x86_64":
            items.append(RequirementItem("Intel CPU (x86_64)", True, arch))
        elif arch == "arm64":
            items.append(
                RequirementItem(
                    "Intel CPU (x86_64)",
                    False,
                    "arm64",
                    "Apple Silicon is untested; Intel (x86_64) is supported.",
                )
            )
        else:
            items.append(
                RequirementItem(
                    "Intel CPU (x86_64)",
                    False,
                    arch or "unknown",
                    "An Intel x86_64 Mac is required.",
                )
            )
    else:
        pkg_exe = shutil.which("pkg-config")
        if pkg_exe:
            _, ver = _run_first_line([pkg_exe, "--version"])
            items.append(RequirementItem("pkg-config", True, f"pkg-config {ver}" if ver else pkg_exe))
        else:
            items.append(
                RequirementItem(
                    "pkg-config",
                    False,
                    "Not found",
                    "Install pkg-config (see apt command below).",
                )
            )

        # Match scripts/build_linux.sh compiler detection (CC, CXX, clang-20..22).
        cc_val = os.environ.get("CC", "").strip()
        cxx_val = os.environ.get("CXX", "").strip()
        if not cc_val and not cxx_val:
            for c_cand, cxx_cand in (
                ("clang-20", "clang++-20"),
                ("clang", "clang++"),
                ("clang-21", "clang++-21"),
                ("clang-22", "clang++-22"),
            ):
                if shutil.which(c_cand) and shutil.which(cxx_cand):
                    if _clang_major(cxx_cand) >= 20:
                        cc_val, cxx_val = c_cand, cxx_cand
                        break
        elif cc_val and not cxx_val:
            cxx_val = cc_val.replace("clang", "clang++", 1)
        elif cxx_val and not cc_val:
            cc_val = cxx_val.replace("clang++", "clang", 1)

        cc_path = _abs_exe(cc_val) if cc_val else None
        cxx_path = _abs_exe(cxx_val) if cxx_val else None
        if cc_path and cxx_path:
            cc_maj = _clang_major(cc_path)
            cxx_maj = _clang_major(cxx_path)
            _, cxx_ver = _run_first_line([cxx_path, "--version"])
            if cc_maj >= 20 and cxx_maj >= 20:
                items.append(RequirementItem("Clang 20+", True, f"{Path(cxx_path).name} ({cxx_ver})"))
            else:
                items.append(
                    RequirementItem(
                        "Clang 20+",
                        False,
                        cxx_ver or f"{cc_path}",
                        "Install clang-20 (or newer) or set CC and CXX.",
                    )
                )
        else:
            items.append(
                RequirementItem(
                    "Clang 20+",
                    False,
                    "Not found",
                    "Install clang-20 (or newer) or set CC and CXX.",
                )
            )

        # Match scripts/build_linux.sh linker detection (REX_LLD, ld.lld-20, ld.lld, ld.lld-21).
        rex_lld = os.environ.get("REX_LLD", "").strip()
        lld_path: str | None = None
        if rex_lld:
            lld_path = _abs_exe(rex_lld)
        else:
            for cand in ("ld.lld-20", "ld.lld", "ld.lld-21"):
                found = _abs_exe(cand)
                if found:
                    lld_path = found
                    break

        if not lld_path:
            items.append(
                RequirementItem(
                    "lld 20.x",
                    False,
                    f"Not found ({rex_lld})" if rex_lld else "Not found",
                    "Install lld-20 or set REX_LLD=/path/to/ld.lld-20.",
                )
            )
        else:
            _, lld_ver = _run_first_line([lld_path, "--version"])
            m = LLD_VER_RE.search(lld_ver)
            lld_maj = int(m.group(1)) if m else 0
            if lld_maj == 20:
                items.append(RequirementItem("lld 20.x", True, f"{Path(lld_path).name} ({lld_ver})"))
            elif lld_maj >= 21:
                items.append(
                    RequirementItem(
                        "lld 20.x",
                        False,
                        f"Found lld {lld_maj}",
                        "lld 21+ breaks exception unwinding. Install lld-20 or set REX_LLD=/path/to/ld.lld-20.",
                    )
                )
            else:
                items.append(
                    RequirementItem(
                        "lld 20.x",
                        False,
                        lld_ver or lld_path,
                        "Install lld-20 or set REX_LLD=/path/to/ld.lld-20.",
                    )
                )

    return items, vulkan_env


class RequirementsWorker(QThread):
    finished_check = Signal(list, object)

    def __init__(self, is_mac: bool, vulkan_override: Path | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._is_mac = is_mac
        self._vulkan_override = vulkan_override

    def run(self) -> None:
        items, vulkan_env = check_requirements(self._is_mac, self._vulkan_override)
        self.finished_check.emit(items, vulkan_env)


def _write_executable(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def prepare_dry_run_repo(target_dir: Path | None = None) -> tuple[Path, bool]:
    """Create a temp copy of the repo layout with stand-in build/launcher scripts."""
    owns_dir = target_dir is None
    if target_dir is None:
        root = Path(tempfile.mkdtemp(prefix="zeroday-dryrun-"))
    else:
        root = target_dir.resolve()
        root.mkdir(parents=True, exist_ok=True)

    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "zeroday").mkdir(parents=True, exist_ok=True)
    (root / "run" / "logs").mkdir(parents=True, exist_ok=True)

    def _standin_build_script(plat_dir: str) -> str:
        return f"""#!/bin/bash
set -euo pipefail
trap 'exit 143' TERM INT
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SDK="$ROOT/sdk"
GAME="$ROOT/zeroday"
JOBS="${{JOBS:-2}}"
DELAY="${{ZERODAY_DRYRUN_STEP_DELAY:-0.03}}"

echo "[dry-run] Starting build ({plat_dir}, JOBS=$JOBS)"

if [ ! -x "$SDK/bin/rexglue" ]; then
  echo "[dry-run] Configuring ReXGlue SDK..."
  for i in 2 4 6 8 10 12 14 16 18 20 22 24 26 28 30 32 34 36 38 40; do
    echo "[$i/40] Building CXX object sdk/src/unit_$i.cpp.o"
    sleep "$DELAY"
  done
  mkdir -p "$SDK/bin"
  cat > "$SDK/bin/rexglue" <<'REXEOF'
#!/bin/bash
set -euo pipefail
if [ "${{1:-}}" = "--version" ]; then
  echo "rexglue 0.1.0-dryrun"
  exit 0
fi
if [ "${{1:-}}" = "vfs" ] && [ "${{2:-}}" = "dump" ]; then
  SRC="${{3:?missing source}}"
  DEST="${{4:?missing dest}}"
  if [ ! -f "$SRC" ]; then
    echo "rexglue: package not found: $SRC" >&2
    exit 1
  fi
  echo "[dry-run] rexglue vfs dump $SRC -> $DEST"
  mkdir -p "$DEST"
  if [ "$(basename "$DEST")" = "game" ]; then
    : > "$DEST/default.xex"
    echo "[dry-run] Wrote $DEST/default.xex"
  else
    : > "$DEST/pack_data.bin"
    echo "[dry-run] Wrote $DEST/pack_data.bin"
  fi
  exit 0
fi
echo "rexglue: unsupported dry-run arguments: $*" >&2
exit 1
REXEOF
  chmod +x "$SDK/bin/rexglue"
fi

"$SDK/bin/rexglue" --version

if [ ! -f "$ROOT/game/default.xex" ]; then
  echo "The SDK is ready. Now extract your own copy of the game into game/ so that game/default.xex exists:"
  echo "  \\"$SDK/bin/rexglue\\" vfs dump <your 584109B7 package> \\"$ROOT/game\\""
  echo "then run this script again."
  exit 1
fi

echo "[dry-run] Running codegen and building 0 Day Attack on Earth..."
for i in 2 4 6 8 10 12 14 16 18 20 22 24 26 28 30 32 34 36 38 40; do
  echo "[$i/40] Building CXX object zeroday/generated/ppc_$i.cpp.o"
  sleep "$DELAY"
done

mkdir -p "$GAME/out/build/{plat_dir}"
cat > "$GAME/out/build/{plat_dir}/zeroday" <<'BINEOF'
#!/bin/bash
echo "[dry-run] zeroday binary stub"
BINEOF
chmod +x "$GAME/out/build/{plat_dir}/zeroday"
echo "Built $GAME/out/build/{plat_dir}/zeroday."
"""

    _write_executable(root / "scripts" / "build_linux.sh", _standin_build_script("linux-amd64"))
    _write_executable(root / "scripts" / "build_mac.sh", _standin_build_script("mac-amd64"))

    stub_launcher = (
        "#!/bin/bash\n"
        'echo "[dry-run] Would launch 0 Day Attack on Earth '
        "(ZERODAY_FULLSCREEN=${ZERODAY_FULLSCREEN:-0} "
        "ZERODAY_TEXTURE_DUMP=${ZERODAY_TEXTURE_DUMP:-0} "
        'ZERODAY_HD=${ZERODAY_HD:-0})"\n'
    )
    _write_executable(root / "play.sh", stub_launcher)
    _write_executable(root / "Play 0 Day.command", stub_launcher)

    # Stand-in HD texture pack tooling and seeded texture dumps for dry-run.
    dump_dir = root / TEXTURE_DUMP_REL
    if not dump_dir.exists():
        dump_dir.mkdir(parents=True, exist_ok=True)
        for name in HD_DRYRUN_SEED_FILES:
            (dump_dir / name).write_bytes(b"")

    req_hd = root / "requirements-hd.txt"
    if not req_hd.exists():
        req_hd.write_text("# Dry-run placeholder for HD texture pack dependencies.\n", encoding="utf-8")

    mock_python = """#!/bin/bash
set -euo pipefail
trap 'exit 143' TERM INT
DELAY="${ZERODAY_DRYRUN_STEP_DELAY:-0.03}"
SELF_DIR="$(cd "$(dirname "$0")" && pwd)"

if [ "${1:-}" = "-m" ] && [ "${2:-}" = "venv" ]; then
  VENV_DIR="${3:?missing venv dir}"
  echo "[dry-run] Creating HD texture environment in $VENV_DIR..."
  sleep "$DELAY"
  mkdir -p "$VENV_DIR/bin"
  cp "$0" "$VENV_DIR/bin/python"
  chmod +x "$VENV_DIR/bin/python"
  echo "[dry-run] Created $VENV_DIR"
  exit 0
fi

if [ "${1:-}" = "-m" ] && [ "${2:-}" = "pip" ]; then
  VENV_ROOT="$(cd "$SELF_DIR/.." && pwd)"
  echo "[dry-run] Installing HD upscaler packages (one-time download of about 1 GB)..."
  sleep "$DELAY"
  echo "[dry-run] Collecting torch, torchvision, numpy, spandrel, pillow..."
  sleep "$DELAY"
  : > "$VENV_ROOT/.dryrun_torch_ready"
  echo "[dry-run] Successfully installed HD upscaler packages."
  exit 0
fi

if [ "${1:-}" = "-c" ]; then
  CODE="${2:-}"
  if [[ "$CODE" == *"torch"* ]]; then
    VENV_ROOT="$(cd "$SELF_DIR/.." && pwd)"
    [ -f "$VENV_ROOT/.dryrun_torch_ready" ] && exit 0 || exit 1
  fi
  if [[ "$CODE" == *"version_info"* ]]; then
    echo "3 12"
    exit 0
  fi
  exit 0
fi

if [ $# -ge 1 ] && [ -f "$1" ]; then
  exec bash "$@"
fi
echo "[dry-run] mock python3: unsupported args: $*" >&2
exit 1
"""
    _write_executable(root / "mock-bin" / "python3", mock_python)

    mock_upscaler = """#!/bin/bash
set -euo pipefail
trap 'exit 143' TERM INT
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DUMP_DIR="$ROOT/run/texture_dump"
OUT_DIR="$ROOT/run/hd-pack"
DELAY="${ZERODAY_DRYRUN_STEP_DELAY:-0.03}"

shopt -s nullglob
FILES=("$DUMP_DIR"/*.dds)
TOTAL=${#FILES[@]}
if [ "$TOTAL" -eq 0 ]; then
  echo "Error: no .dds textures found in $DUMP_DIR" >&2
  exit 1
fi

mkdir -p "$OUT_DIR"
echo "[dry-run] Device: cpu | Found $TOTAL dumps ($TOTAL to upscale)"
DONE=0
for SRC in "${FILES[@]}"; do
  NAME="$(basename "$SRC")"
  STEM="${NAME%.dds}"
  sleep "$DELAY"
  printf 'DDS \\0\\0\\0\\0DRYRUN' > "$OUT_DIR/$NAME"
  DONE=$((DONE + 1))
  echo "[$DONE/$TOTAL] $STEM 256x256 -> 1024x1024 (x4 DXT1 mips=9) 0.1s | ETA 0s"
done
echo "Done: upscaled $DONE texture(s) into $OUT_DIR in 0s."
"""
    _write_executable(root / "tools" / "make_hd_pack.py", mock_upscaler)

    # Stand-in Vulkan setup-env.sh for macOS dry-run.
    mock_vk = root / "mock-vulkan" / "setup-env.sh"
    mock_vk.parent.mkdir(parents=True, exist_ok=True)
    mock_vk.write_text("export VULKAN_SDK=\"$(cd \"$(dirname \"${BASH_SOURCE[0]}\")\" && pwd)\"\n", encoding="utf-8")

    return root, owns_dir


class StepCard(QFrame):
    """A visual card for one setup step with a status pill."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("StepCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.status = "todo"

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 8, 12, 10)
        outer.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(8)

        self.badge = QLabel("To do")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setFixedWidth(78)

        self.title_label = QLabel(title)
        title_font = QFont()
        title_font.setBold(True)
        title_font.setPointSize(10)
        self.title_label.setFont(title_font)

        self.summary_label = QLabel("")
        self.summary_label.setStyleSheet("color: #555;")

        header.addWidget(self.badge)
        header.addWidget(self.title_label)
        header.addWidget(self.summary_label, 1)
        outer.addLayout(header)

        self.body = QVBoxLayout()
        self.body.setContentsMargins(6, 2, 0, 0)
        self.body.setSpacing(5)
        outer.addLayout(self.body)

        self.set_status("todo")

    def set_status(self, state: str, summary: str = "") -> None:
        self.status = state
        if state == "done":
            self.badge.setText("Done")
            self.badge.setStyleSheet(
                "background-color: #1f7a3f; color: white; border-radius: 4px; padding: 2px 6px; font-weight: bold;"
            )
        elif state == "failed":
            self.badge.setText("Failed")
            self.badge.setStyleSheet(
                "background-color: #b82e2e; color: white; border-radius: 4px; padding: 2px 6px; font-weight: bold;"
            )
        elif state == "running":
            self.badge.setText("Running")
            self.badge.setStyleSheet(
                "background-color: #1d63b8; color: white; border-radius: 4px; padding: 2px 6px; font-weight: bold;"
            )
        elif state == "optional":
            self.badge.setText("Optional")
            self.badge.setStyleSheet(
                "background-color: #d6dae0; color: #2b3038; border-radius: 4px; padding: 2px 6px; font-weight: bold;"
            )
        else:
            self.badge.setText("To do")
            self.badge.setStyleSheet(
                "background-color: #d6dae0; color: #2b3038; border-radius: 4px; padding: 2px 6px; font-weight: bold;"
            )
        self.summary_label.setText(summary)


class SetupWindow(QMainWindow):
    requirements_checked = Signal(bool)
    build_finished = Signal(bool, str)
    hd_finished = Signal(bool, str)

    def __init__(
        self,
        repo_root: Path,
        dry_run: bool = False,
        dry_run_dir: Path | None = None,
        suppress_dialogs: bool = False,
    ) -> None:
        super().__init__()
        self.repo_root = repo_root.resolve()
        self.dry_run = dry_run
        self.is_mac = sys.platform == "darwin"
        self.suppress_dialogs = suppress_dialogs

        self._owns_dry_run_dir = False
        if self.dry_run:
            self.work_root, self._owns_dry_run_dir = prepare_dry_run_repo(dry_run_dir)
            if self._owns_dry_run_dir:
                atexit.register(shutil.rmtree, self.work_root, True)
        else:
            self.work_root = self.repo_root

        self.vulkan_override: Path | None = None
        self.vulkan_setup_env: Path | None = None
        self.requirements_items: list[RequirementItem] = []
        self.requirements_ok = False
        self._req_worker: RequirementsWorker | None = None

        self.selected_game_package: Path | None = None
        self.selected_map_packs: list[Path] = []

        self._proc: QProcess | None = None
        self._kill_timer: QTimer | None = None
        self._build_phases: list[BuildPhase] = []
        self._phase_index = -1
        self._phase_ranges: list[tuple[float, float]] = []
        self._phase_output_lines: list[str] = []
        self._recent_lines: deque[str] = deque(maxlen=20)
        self._line_buf = ""
        self._log_file = None
        self._log_path: Path | None = None
        self._cancelling = False
        self._building = False
        self._active_task: str | None = None  # "build" or "hd"
        self.last_error_text = ""

        self.setWindowTitle(
            "0 Day Attack on Earth — Setup (Dry Run)" if self.dry_run else "0 Day Attack on Earth — Setup"
        )
        self.resize(860, 980)
        self._build_ui()
        self.refresh_state()
        self.run_requirements_check()

    def game_binary_path(self) -> Path:
        plat = "mac-amd64" if self.is_mac else "linux-amd64"
        return self.work_root / "zeroday" / "out" / "build" / plat / "zeroday"

    def build_script_path(self) -> Path:
        return self.work_root / "scripts" / ("build_mac.sh" if self.is_mac else "build_linux.sh")

    def launcher_path(self) -> Path:
        return self.work_root / ("Play 0 Day.command" if self.is_mac else "play.sh")

    def sdk_rexglue_path(self) -> Path:
        return self.work_root / "sdk" / "bin" / "rexglue"

    def texture_dump_dir(self) -> Path:
        return self.work_root / TEXTURE_DUMP_REL

    def hd_pack_dir(self) -> Path:
        return self.work_root / HD_PACK_REL

    def hd_venv_dir(self) -> Path:
        return self.work_root / HD_VENV_REL

    def hd_venv_python(self) -> Path:
        return self.hd_venv_dir() / "bin" / "python"

    def collected_texture_count(self) -> int:
        return _count_dds(self.texture_dump_dir())

    def hd_pack_texture_count(self) -> int:
        return _count_dds(self.hd_pack_dir())

    def _build_ui(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow { background-color: #f4f6f8; }
            QFrame#StepCard {
                background-color: #ffffff;
                border: 1px solid #d5dbe3;
                border-radius: 6px;
            }
            QPushButton {
                padding: 4px 12px;
                border: 1px solid #bcc4cf;
                border-radius: 4px;
                background-color: #f8f9fb;
            }
            QPushButton:hover { background-color: #eceff4; }
            QPushButton:disabled { color: #8c95a3; background-color: #f0f2f5; }
            QPushButton#PrimaryBtn {
                background-color: #1d63b8;
                color: white;
                border-color: #164f94;
                font-weight: bold;
            }
            QPushButton#PrimaryBtn:hover { background-color: #1855a0; }
            QPushButton#PrimaryBtn:disabled { background-color: #9ab5d8; border-color: #9ab5d8; color: #eef3fa; }
            """
        )

        central = QWidget(self)
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(14, 10, 14, 10)
        root_layout.setSpacing(8)

        if self.dry_run:
            banner = QLabel(f"DRY-RUN MODE — operating in temporary folder: {self.work_root}")
            banner.setStyleSheet(
                "background-color: #fff3cd; color: #664d03; border: 1px solid #ffecb5; "
                "border-radius: 4px; padding: 5px 8px; font-weight: bold;"
            )
            root_layout.addWidget(banner)

        # --- Step 1: Requirements ---
        self.req_card = StepCard("1. Requirements")
        self.req_grid = QGridLayout()
        self.req_grid.setContentsMargins(0, 0, 0, 0)
        self.req_grid.setHorizontalSpacing(10)
        self.req_grid.setVerticalSpacing(3)
        self.req_card.body.addLayout(self.req_grid)

        # Linux apt hint box (hidden unless something is missing on Linux).
        self.apt_container = QWidget()
        apt_layout = QVBoxLayout(self.apt_container)
        apt_layout.setContentsMargins(0, 4, 0, 0)
        apt_layout.setSpacing(3)
        apt_header = QHBoxLayout()
        apt_header.addWidget(QLabel("Ubuntu / Debian install command:"))
        self.copy_apt_btn = QPushButton("Copy apt command")
        self.copy_apt_btn.clicked.connect(self._copy_apt_command)
        apt_header.addStretch(1)
        apt_header.addWidget(self.copy_apt_btn)
        apt_layout.addLayout(apt_header)

        self.apt_box = QPlainTextEdit(LINUX_APT_COMMAND)
        self.apt_box.setReadOnly(True)
        mono_small = QFont("Monospace")
        mono_small.setStyleHint(QFont.StyleHint.TypeWriter)
        mono_small.setPointSize(8)
        self.apt_box.setFont(mono_small)
        self.apt_box.setFixedHeight(64)
        apt_layout.addWidget(self.apt_box)
        self.apt_container.setVisible(False)
        self.req_card.body.addWidget(self.apt_container)

        req_btns = QHBoxLayout()
        self.check_again_btn = QPushButton("Check again")
        self.check_again_btn.clicked.connect(self.run_requirements_check)
        req_btns.addWidget(self.check_again_btn)

        if self.is_mac:
            self.vulkan_pick_btn = QPushButton("Locate Vulkan SDK...")
            self.vulkan_pick_btn.clicked.connect(self.pick_vulkan_folder)
            req_btns.addWidget(self.vulkan_pick_btn)

        req_btns.addStretch(1)
        self.req_card.body.addLayout(req_btns)
        root_layout.addWidget(self.req_card)

        # --- Step 2: Game package ---
        self.game_card = StepCard("2. Game package")
        self.game_info_label = QLabel("")
        self.game_info_label.setWordWrap(True)
        self.game_card.body.addWidget(self.game_info_label)

        game_btns = QHBoxLayout()
        self.pick_pkg_btn = QPushButton("Choose 584109B7 package...")
        self.pick_pkg_btn.clicked.connect(self.pick_game_package)
        self.pick_extracted_btn = QPushButton("I already extracted it...")
        self.pick_extracted_btn.clicked.connect(self.pick_extracted_folder)
        game_btns.addWidget(self.pick_pkg_btn)
        game_btns.addWidget(self.pick_extracted_btn)
        game_btns.addStretch(1)
        self.game_card.body.addLayout(game_btns)
        root_layout.addWidget(self.game_card)

        # --- Step 3: Map packs (optional) ---
        self.packs_card = StepCard("3. Map packs (optional)")
        self.packs_info_label = QLabel("")
        self.packs_info_label.setWordWrap(True)
        self.packs_card.body.addWidget(self.packs_info_label)

        packs_btns = QHBoxLayout()
        self.add_packs_btn = QPushButton("Add map packs...")
        self.add_packs_btn.clicked.connect(self.pick_map_packs)
        self.clear_packs_btn = QPushButton("Clear selected")
        self.clear_packs_btn.clicked.connect(self.clear_selected_map_packs)
        packs_btns.addWidget(self.add_packs_btn)
        packs_btns.addWidget(self.clear_packs_btn)
        packs_btns.addStretch(1)
        self.packs_card.body.addLayout(packs_btns)
        root_layout.addWidget(self.packs_card)

        # --- Step 4: Build ---
        self.build_card = StepCard("4. Build")
        build_controls = QHBoxLayout()
        self.build_btn = QPushButton("Build")
        self.build_btn.setObjectName("PrimaryBtn")
        self.build_btn.clicked.connect(self.start_build)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel_build)

        cpu_count = max(1, os.cpu_count() or 1)
        self.jobs_spin = QSpinBox()
        self.jobs_spin.setRange(1, cpu_count)
        self.jobs_spin.setValue(max(1, cpu_count // 2))

        build_controls.addWidget(self.build_btn)
        build_controls.addWidget(self.cancel_btn)
        build_controls.addSpacing(12)
        build_controls.addWidget(QLabel("Parallel jobs:"))
        build_controls.addWidget(self.jobs_spin)
        build_controls.addStretch(1)
        self.build_card.body.addLayout(build_controls)

        self.phase_label = QLabel("Ready to build.")
        self.build_card.body.addWidget(self.phase_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.build_card.body.addWidget(self.progress_bar)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        mono = QFont("Monospace")
        mono.setStyleHint(QFont.StyleHint.TypeWriter)
        mono.setPointSize(9)
        self.log_view.setFont(mono)
        self.log_view.setStyleSheet("background-color: #161a20; color: #e6edf3; border-radius: 4px;")
        self.log_view.setMinimumHeight(170)
        self.build_card.body.addWidget(self.log_view, 1)

        root_layout.addWidget(self.build_card, 1)

        # --- Step 5: HD textures (optional) ---
        self.hd_card = StepCard("5. HD textures (optional)")
        self.hd_desc_label = QLabel(
            "Textures you see while playing are saved, then upscaled into an HD pack on your machine. "
            "Play each stage you want in HD once with collecting on."
        )
        self.hd_desc_label.setWordWrap(True)
        self.hd_desc_label.setStyleSheet("color: #444;")
        self.hd_card.body.addWidget(self.hd_desc_label)

        collect_row = QHBoxLayout()
        self.collect_textures_cb = QCheckBox("Collect textures while playing")
        self.collected_count_label = QLabel("0 textures collected")
        self.collected_count_label.setStyleSheet("color: #555;")
        collect_row.addWidget(self.collect_textures_cb)
        collect_row.addSpacing(8)
        collect_row.addWidget(self.collected_count_label)
        collect_row.addStretch(1)
        self.hd_card.body.addLayout(collect_row)

        make_hd_row = QHBoxLayout()
        self.make_hd_btn = QPushButton("Make HD pack")
        self.make_hd_btn.clicked.connect(self.start_hd_pack)
        self.hd_reason_label = QLabel("")
        self.hd_reason_label.setStyleSheet("color: #555;")
        self.hd_reason_label.setWordWrap(True)
        make_hd_row.addWidget(self.make_hd_btn)
        make_hd_row.addSpacing(8)
        make_hd_row.addWidget(self.hd_reason_label, 1)
        self.hd_card.body.addLayout(make_hd_row)

        use_hd_row = QHBoxLayout()
        self.use_hd_cb = QCheckBox("Use HD pack")
        self.use_hd_cb.setEnabled(False)
        self.hd_pack_count_label = QLabel("0 textures in pack")
        self.hd_pack_count_label.setStyleSheet("color: #555;")
        use_hd_row.addWidget(self.use_hd_cb)
        use_hd_row.addSpacing(8)
        use_hd_row.addWidget(self.hd_pack_count_label)
        use_hd_row.addStretch(1)
        self.hd_card.body.addLayout(use_hd_row)

        root_layout.addWidget(self.hd_card)

        # --- Step 6: Play ---
        self.play_card = StepCard("6. Play")
        play_row = QHBoxLayout()
        self.play_btn = QPushButton("Play")
        self.play_btn.setObjectName("PrimaryBtn")
        self.play_btn.clicked.connect(self.launch_game)

        self.fullscreen_cb = QCheckBox("Fullscreen")
        play_row.addWidget(self.play_btn)
        play_row.addWidget(self.fullscreen_cb)
        play_row.addSpacing(12)

        if self.is_mac:
            dock_hint = QLabel("Tip: drag 'Play 0 Day.command' into your Dock for quick access.")
            dock_hint.setStyleSheet("color: #444;")
            play_row.addWidget(dock_hint)
        else:
            self.desktop_btn = QPushButton("Add to app menu")
            self.desktop_btn.clicked.connect(self.add_to_app_menu)
            play_row.addWidget(self.desktop_btn)

        play_row.addStretch(1)
        self.play_card.body.addLayout(play_row)
        root_layout.addWidget(self.play_card)

    def _show_error(self, title: str, message: str) -> None:
        self.last_error_text = f"{title}: {message}"
        if not self.suppress_dialogs:
            QMessageBox.critical(self, title, message)

    def _show_info(self, title: str, message: str) -> None:
        if not self.suppress_dialogs:
            QMessageBox.information(self, title, message)

    def _copy_apt_command(self) -> None:
        QApplication.clipboard().setText(LINUX_APT_COMMAND)
        self.copy_apt_btn.setText("Copied")
        QTimer.singleShot(1500, lambda: self.copy_apt_btn.setText("Copy apt command"))

    # --- Step 1: Requirements ---
    def run_requirements_check(self) -> None:
        if self._req_worker is not None and self._req_worker.isRunning():
            return
        self.check_again_btn.setEnabled(False)
        self.req_card.set_status("running", "Checking tools...")
        self._req_worker = RequirementsWorker(self.is_mac, self.vulkan_override, self)
        self._req_worker.finished_check.connect(self._on_requirements_checked)
        self._req_worker.start()

    def _on_requirements_checked(self, items: list[RequirementItem], vulkan_env: object) -> None:
        self.check_again_btn.setEnabled(True)
        self.requirements_items = items
        self.vulkan_setup_env = vulkan_env if isinstance(vulkan_env, Path) else None
        self.requirements_ok = all(item.ok for item in items)

        while self.req_grid.count():
            child = self.req_grid.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.deleteLater()

        for row, item in enumerate(items):
            mark = QLabel("OK" if item.ok else "MISS")
            mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
            mark.setFixedWidth(42)
            if item.ok:
                mark.setStyleSheet(
                    "background-color: #e6f4ea; color: #137333; border-radius: 3px; font-weight: bold; padding: 1px 4px;"
                )
            else:
                mark.setStyleSheet(
                    "background-color: #fce8e6; color: #a50e0e; border-radius: 3px; font-weight: bold; padding: 1px 4px;"
                )

            name_lbl = QLabel(item.name)
            name_lbl.setStyleSheet("font-weight: bold;")

            info_text = item.detail if item.ok else f"{item.detail} — {item.hint}"
            info_lbl = QLabel(info_text)
            info_lbl.setStyleSheet("color: #333;" if item.ok else "color: #9e1c1c;")
            info_lbl.setWordWrap(True)

            self.req_grid.addWidget(mark, row, 0)
            self.req_grid.addWidget(name_lbl, row, 1)
            self.req_grid.addWidget(info_lbl, row, 2)
        self.req_grid.setColumnStretch(2, 1)

        missing = sum(1 for item in items if not item.ok)
        if missing == 0:
            self.req_card.set_status("done", "All required tools found")
        else:
            self.req_card.set_status("failed", f"{missing} missing")

        if not self.is_mac:
            self.apt_container.setVisible(missing > 0)

        self.requirements_checked.emit(self.requirements_ok)

    def pick_vulkan_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Vulkan SDK folder", str(Path.home()))
        if not folder:
            return
        chosen = Path(folder)
        if find_vulkan_setup_env(chosen) is None:
            self._show_error(
                "Vulkan SDK not found",
                f"Could not find setup-env.sh inside:\n{chosen}\n\nPick the Vulkan SDK version folder that contains setup-env.sh.",
            )
            return
        self.vulkan_override = chosen
        self.run_requirements_check()

    # --- Step 2: Game package ---
    def set_game_package(self, path: Path) -> None:
        self.selected_game_package = path.resolve()
        self.refresh_state()

    def link_extracted_game_folder(self, folder: Path) -> bool:
        folder = folder.resolve()
        if not (folder / "default.xex").is_file():
            self._show_error(
                "Invalid game folder",
                f"The selected folder does not contain default.xex:\n{folder}",
            )
            return False

        game_path = self.work_root / "game"
        if game_path.is_symlink():
            game_path.unlink()
        elif game_path.exists():
            if game_path.is_dir() and not any(game_path.iterdir()):
                game_path.rmdir()
            else:
                self._show_error(
                    "game/ already exists",
                    f"Cannot replace existing folder:\n{game_path}\n\nRemove or rename it first if you want to link another folder.",
                )
                return False

        os.symlink(folder, game_path, target_is_directory=True)
        self.selected_game_package = None
        self.refresh_state()
        return True

    def pick_game_package(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose 584109B7 game package",
            str(Path.home()),
            "All files (*)",
        )
        if file_path:
            self.set_game_package(Path(file_path))

    def pick_extracted_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self,
            "Choose extracted game folder (containing default.xex)",
            str(Path.home()),
        )
        if folder:
            self.link_extracted_game_folder(Path(folder))

    # --- Step 3: Map packs ---
    def add_map_packs(self, paths: list[Path]) -> None:
        existing = {p.resolve() for p in self.selected_map_packs}
        for p in paths:
            rp = p.resolve()
            if rp not in existing:
                self.selected_map_packs.append(rp)
                existing.add(rp)
        self.refresh_state()

    def pick_map_packs(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Choose add-on map pack packages",
            str(Path.home()),
            "All files (*)",
        )
        if files:
            self.add_map_packs([Path(f) for f in files])

    def clear_selected_map_packs(self) -> None:
        self.selected_map_packs.clear()
        self.refresh_state()

    def installed_map_packs(self) -> list[str]:
        dest = self.work_root / MAP_PACK_DEST_REL
        if not dest.is_dir():
            return []
        return sorted(p.name for p in dest.iterdir() if p.is_dir())

    # --- Resume / folder state inspection ---
    def refresh_state(self) -> None:
        # Step 2 state
        game_dir = self.work_root / "game"
        game_xex = game_dir / "default.xex"
        if game_xex.is_file():
            if game_dir.is_symlink():
                self.game_info_label.setText(f"Linked to: {os.readlink(game_dir)} (default.xex found)")
            else:
                self.game_info_label.setText(f"Found: {game_xex}")
            self.game_card.set_status("done", "game/default.xex ready")
        elif self.selected_game_package is not None:
            self.game_info_label.setText(
                f"Selected package: {self.selected_game_package} (will extract during Build)"
            )
            self.game_card.set_status("todo", "Package selected")
        else:
            self.game_info_label.setText(
                "Pick your 584109B7 XBLA package file, or point to an already-extracted folder."
            )
            self.game_card.set_status("todo", "Not selected")

        # Step 3 state
        installed = self.installed_map_packs()
        parts: list[str] = []
        if installed:
            parts.append("Installed: " + ", ".join(installed))
        if self.selected_map_packs:
            parts.append("Queued to extract: " + ", ".join(p.name for p in self.selected_map_packs))
        if not parts:
            parts.append("No map packs installed or selected. Add any add-on packages you own, or skip this step.")
        self.packs_info_label.setText("\n".join(parts))
        self.clear_packs_btn.setEnabled(bool(self.selected_map_packs) and not self._building)

        if installed and not self.selected_map_packs:
            self.packs_card.set_status("done", f"{len(installed)} installed")
        elif self.selected_map_packs:
            self.packs_card.set_status("todo", f"{len(self.selected_map_packs)} queued")
        else:
            self.packs_card.set_status("todo", "Optional")

        # Step 4, Step 5 (HD textures) & Step 6 (Play) state
        sdk_ready = self._is_executable(self.sdk_rexglue_path())
        binary_ready = self._is_executable(self.game_binary_path())

        if not self._building:
            if binary_ready and not self.selected_map_packs:
                self.build_card.set_status("done", "Game binary built")
                if self.phase_label.text() == "Ready to build.":
                    self.progress_bar.setValue(100)
                    self.phase_label.setText("Already built.")
            elif binary_ready and self.selected_map_packs:
                self.build_card.set_status("todo", "Map packs ready to extract")
            elif sdk_ready:
                self.build_card.set_status("todo", "SDK ready (pass 1 will be skipped)")
            else:
                if self.build_card.status != "failed":
                    self.build_card.set_status("todo", "Not built yet")

        self._refresh_hd_state()

        self.play_btn.setEnabled(binary_ready and not self._building)
        if binary_ready:
            self.play_card.set_status("done", "Ready to play")
        else:
            self.play_card.set_status("todo", "Build the game first")

    def _find_hd_python(self) -> str | None:
        if self.dry_run:
            return str(self.work_root / "mock-bin" / "python3")
        base_py = getattr(sys, "_base_executable", None)
        if base_py and os.path.isfile(base_py) and os.access(base_py, os.X_OK):
            return base_py
        if sys.executable and os.path.isfile(sys.executable) and os.access(sys.executable, os.X_OK):
            return sys.executable
        return shutil.which("python3")

    def _hd_venv_has_torch(self) -> bool:
        venv_py = self.hd_venv_python()
        if not self._is_executable(venv_py):
            return False
        rc, _ = _run_first_line(
            [
                str(venv_py),
                "-c",
                "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('torch') else 1)",
            ],
            timeout=10.0,
        )
        return rc == 0

    def _refresh_hd_state(self) -> None:
        dump_count = self.collected_texture_count()
        hd_count = self.hd_pack_texture_count()

        self.collected_count_label.setText(f"{_texture_count_text(dump_count)} collected")
        self.hd_pack_count_label.setText(f"{_texture_count_text(hd_count)} in pack")
        if hd_count > 0:
            self.use_hd_cb.setEnabled(True)
        else:
            self.use_hd_cb.setChecked(False)
            self.use_hd_cb.setEnabled(False)

        if self._active_task == "hd":
            self.make_hd_btn.setEnabled(False)
            self.hd_reason_label.setText("Making HD pack...")
        elif self._building:
            self.make_hd_btn.setEnabled(False)
            self.hd_reason_label.setText("Build is running.")
        elif dump_count == 0:
            self.make_hd_btn.setEnabled(False)
            self.hd_reason_label.setText("Collect textures while playing first.")
        else:
            py_ok = True
            py_reason = ""
            if not self._is_executable(self.hd_venv_python()):
                py_exe = self._find_hd_python()
                if not py_exe:
                    py_ok = False
                    py_reason = "Python 3 not found."
                else:
                    py_ver = (3, 12) if self.dry_run else _python_major_minor(py_exe)
                    py_ok, py_reason = check_hd_python_compat(self.is_mac, platform.machine(), py_ver)
            self.make_hd_btn.setEnabled(py_ok)
            self.hd_reason_label.setText(py_reason)

        if self._active_task != "hd":
            if hd_count > 0:
                self.hd_card.set_status("done", _texture_count_text(hd_count))
            elif self.hd_card.status != "failed":
                self.hd_card.set_status("optional", "")

    @staticmethod
    def _is_executable(path: Path) -> bool:
        return path.is_file() and os.access(path, os.X_OK)

    # --- Step 4: Build orchestration ---
    def _build_script_invocation(self) -> tuple[str, list[str]] | None:
        script = self.build_script_path()
        if self.is_mac:
            setup_env = self.vulkan_setup_env
            if setup_env is None and self.dry_run:
                setup_env = self.work_root / "mock-vulkan" / "setup-env.sh"
            if setup_env is None or not setup_env.is_file():
                self._show_error(
                    "Vulkan SDK required",
                    "Locate your Vulkan SDK (setup-env.sh) in Step 1 before building on macOS.",
                )
                return None
            # Do not enable set -u around sourcing Vulkan's setup-env.sh (it reads unset variables).
            cmd = f"source {shlex.quote(str(setup_env))} && exec {shlex.quote(str(script))}"
            return "bash", ["-c", cmd]
        return "bash", [str(script)]

    def start_build(self) -> bool:
        if self._building:
            return False

        sdk_ready = self._is_executable(self.sdk_rexglue_path())
        game_ready = (self.work_root / "game" / "default.xex").is_file()
        binary_ready = self._is_executable(self.game_binary_path())

        phases: list[BuildPhase] = []

        if not sdk_ready:
            inv = self._build_script_invocation()
            if inv is None:
                return False
            phases.append(BuildPhase("pass1", "Building ReXGlue SDK", inv[0], inv[1], 80.0))

        will_have_game = game_ready
        if not game_ready and self.selected_game_package is not None:
            phases.append(
                BuildPhase(
                    "extract_game",
                    f"Extracting game package ({self.selected_game_package.name})",
                    str(self.sdk_rexglue_path()),
                    ["vfs", "dump", str(self.selected_game_package), str(self.work_root / "game")],
                    5.0,
                )
            )
            will_have_game = True

        if not binary_ready and will_have_game:
            inv = self._build_script_invocation()
            if inv is None:
                return False
            phases.append(BuildPhase("pass2", "Building 0 Day Attack on Earth", inv[0], inv[1], 15.0))

        if self.selected_map_packs:
            pack_weight = 5.0 / len(self.selected_map_packs)
            dest_root = self.work_root / MAP_PACK_DEST_REL
            for pack in list(self.selected_map_packs):
                phases.append(
                    BuildPhase(
                        "extract_pack",
                        f"Extracting map pack ({pack.name})",
                        str(self.sdk_rexglue_path()),
                        ["vfs", "dump", str(pack), str(dest_root / pack.name)],
                        pack_weight,
                        pack_path=pack,
                    )
                )

        if not phases:
            if not game_ready:
                self._show_error(
                    "Game package needed",
                    "The SDK is already built. Pick your 584109B7 game package (or extracted folder) in Step 2, then click Build.",
                )
            else:
                self.phase_label.setText("Everything is already built.")
                self.progress_bar.setValue(100)
                self.refresh_state()
            return False

        self._start_phases(
            task="build",
            phases=phases,
            log_prefix="setup",
            header_title="Setup build",
        )
        return True

    # --- Step 5: HD textures orchestration ---
    def start_hd_pack(self) -> bool:
        if self._building:
            return False

        dump_count = self.collected_texture_count()
        if dump_count == 0:
            self._show_error(
                "No collected textures",
                "Play with 'Collect textures while playing' checked first to collect textures into run/texture_dump/.",
            )
            self._refresh_hd_state()
            return False

        venv_dir = self.hd_venv_dir()
        venv_py = self.hd_venv_python()
        need_venv = not self._is_executable(venv_py)
        need_pip = need_venv or not self._hd_venv_has_torch()

        py_exe: str | None = None
        if need_venv or need_pip:
            py_exe = self._find_hd_python()
            if need_venv and not py_exe:
                self._show_error(
                    "Python 3 not found",
                    "Could not find Python 3 to create the .venv-hd environment.",
                )
                return False
            check_exe = py_exe if need_venv else str(venv_py)
            py_ver = (3, 12) if self.dry_run else (_python_major_minor(check_exe) if check_exe else None)
            py_ok, py_reason = check_hd_python_compat(self.is_mac, platform.machine(), py_ver)
            if not py_ok:
                self.hd_reason_label.setText(py_reason)
                self._show_error("Python 3.12 or older required", py_reason)
                return False

        phases: list[BuildPhase] = []
        if need_venv:
            assert py_exe is not None
            phases.append(
                BuildPhase(
                    "hd_venv",
                    "Creating HD texture environment (.venv-hd)",
                    py_exe,
                    ["-m", "venv", str(venv_dir)],
                    5.0,
                )
            )
        if need_pip:
            req_file = self.work_root / "requirements-hd.txt"
            phases.append(
                BuildPhase(
                    "hd_pip",
                    "Installing HD upscaler packages (one-time ~1 GB download)",
                    str(venv_py),
                    ["-m", "pip", "install", "-r", str(req_file)],
                    15.0,
                )
            )
        upscale_script = self.work_root / "tools" / "make_hd_pack.py"
        phases.append(
            BuildPhase(
                "hd_upscale",
                "Upscaling textures into HD pack",
                str(venv_py),
                [str(upscale_script)],
                80.0,
            )
        )

        extra_note = (
            "Note: first-time setup downloads PyTorch and upscaler packages (one-time download of about 1 GB).\n"
            if need_pip
            else ""
        )
        self._start_phases(
            task="hd",
            phases=phases,
            log_prefix="hd-pack",
            header_title="HD texture pack",
            extra_header=extra_note,
        )
        return True

    def _start_phases(
        self,
        task: str,
        phases: list[BuildPhase],
        log_prefix: str,
        header_title: str,
        extra_header: str = "",
    ) -> None:
        # Normalize phase progress ranges to 0..100.
        total_weight = sum(p.weight for p in phases)
        self._phase_ranges = []
        cursor = 0.0
        for p in phases:
            span = (p.weight / total_weight) * 100.0
            self._phase_ranges.append((cursor, cursor + span))
            cursor += span

        self._build_phases = phases
        self._phase_index = -1
        self._cancelling = False
        self._building = True
        self._active_task = task
        self._recent_lines.clear()
        self._line_buf = ""
        self.last_error_text = ""

        # Prepare log file in run/logs/<log_prefix>-<timestamp>.log
        logs_dir = self.work_root / "run" / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        self._log_path = logs_dir / f"{log_prefix}-{ts}.log"
        self._log_file = self._log_path.open("w", encoding="utf-8")

        self.log_view.clear()
        self._append_log(f"=== {header_title} started ({ts}) ===\nLog file: {self._log_path}\n")
        if extra_header:
            self._append_log(extra_header)

        self.progress_bar.setValue(0)
        self._set_build_controls_enabled(False)
        if task == "hd":
            self.hd_card.set_status("running", "Making HD pack...")
        else:
            self.build_card.set_status("running", "Building...")

        self._run_next_phase()

    def _set_build_controls_enabled(self, idle: bool) -> None:
        self.build_btn.setEnabled(idle)
        self.cancel_btn.setEnabled(not idle)
        self.jobs_spin.setEnabled(idle)
        self.pick_pkg_btn.setEnabled(idle)
        self.pick_extracted_btn.setEnabled(idle)
        self.add_packs_btn.setEnabled(idle)
        self.clear_packs_btn.setEnabled(idle and bool(self.selected_map_packs))
        self.play_btn.setEnabled(idle and self._is_executable(self.game_binary_path()))
        if not idle:
            self.make_hd_btn.setEnabled(False)
            self.hd_reason_label.setText(
                "Making HD pack..." if self._active_task == "hd" else "Build is running."
            )

    def _run_next_phase(self) -> None:
        while True:
            self._phase_index += 1
            if self._phase_index >= len(self._build_phases):
                self._finish_build(True, "complete")
                return

            phase = self._build_phases[self._phase_index]
            # If pass 1 already built the game (because game/default.xex existed), skip pass 2.
            if phase.kind == "pass2" and self._is_executable(self.game_binary_path()):
                _, end_pct = self._phase_ranges[self._phase_index]
                self.progress_bar.setValue(int(round(end_pct)))
                continue
            break

        phase = self._build_phases[self._phase_index]
        start_pct, _ = self._phase_ranges[self._phase_index]
        step_num = self._phase_index + 1
        step_total = len(self._build_phases)
        self.phase_label.setText(f"Phase {step_num}/{step_total}: {phase.label}")
        self.progress_bar.setValue(int(round(start_pct)))
        self._phase_output_lines = []
        self._line_buf = ""

        if phase.kind == "extract_pack":
            (self.work_root / MAP_PACK_DEST_REL).mkdir(parents=True, exist_ok=True)

        self._append_log(f"\n--- [{step_num}/{step_total}] {phase.label} ---\n")

        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.setWorkingDirectory(str(self.work_root))

        env = QProcessEnvironment.systemEnvironment()
        env.insert("JOBS", str(self.jobs_spin.value()))
        env.insert("PYTHONUNBUFFERED", "1")
        proc.setProcessEnvironment(env)

        proc.readyReadStandardOutput.connect(self._on_process_output)
        proc.finished.connect(self._on_phase_finished)
        proc.errorOccurred.connect(self._on_process_error)
        self._proc = proc

        # Start in its own session/process group so Cancel can terminate the entire build tree on both macOS and Linux.
        shim = "import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])"
        proc.start(sys.executable, ["-c", shim, phase.program, *phase.args])

    def _on_process_output(self) -> None:
        if self._proc is None:
            return
        raw = bytes(self._proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        if not raw:
            return
        self._append_log(raw)

        # Split lines cleanly across chunks (handle both \n and \r from ninja).
        self._line_buf += raw
        parts = re.split(r"[\r\n]+", self._line_buf)
        self._line_buf = parts.pop() if parts else ""
        for line in parts:
            self._handle_output_line(line)

    def _handle_output_line(self, line: str) -> None:
        stripped = line.strip()
        if not stripped:
            return
        self._phase_output_lines.append(stripped)
        self._recent_lines.append(stripped)

        if 0 <= self._phase_index < len(self._build_phases):
            phase = self._build_phases[self._phase_index]
            if phase.kind in ("pass1", "pass2", "hd_upscale"):
                m = NINJA_PROGRESS_RE.search(stripped)
                if m:
                    done, total = int(m.group(1)), int(m.group(2))
                    if total > 0:
                        start_pct, end_pct = self._phase_ranges[self._phase_index]
                        frac = min(1.0, max(0.0, done / total))
                        pct = int(round(start_pct + frac * (end_pct - start_pct)))
                        step_num = self._phase_index + 1
                        step_total = len(self._build_phases)
                        self.phase_label.setText(f"Phase {step_num}/{step_total}: {phase.label} ({done}/{total})")
                        self.progress_bar.setValue(pct)

    def _on_process_error(self, error: QProcess.ProcessError) -> None:
        if self._cancelling:
            return
        if error == QProcess.ProcessError.FailedToStart:
            self._append_log("\nFailed to start process.\n")
            self._finish_build(False, "failed", "Could not start the build command.")

    def _on_phase_finished(self, exit_code: int, exit_status: QProcess.ExitStatus) -> None:
        # Drain any remaining output before checking markers.
        self._on_process_output()
        if self._line_buf.strip():
            self._handle_output_line(self._line_buf)
            self._line_buf = ""

        if self._kill_timer is not None:
            self._kill_timer.stop()
            self._kill_timer.deleteLater()
            self._kill_timer = None

        if self._proc is not None:
            self._proc.deleteLater()
            self._proc = None

        if self._cancelling:
            label = "HD pack" if self._active_task == "hd" else "Build"
            self._append_log(f"\n=== {label} cancelled by user ===\n")
            self._finish_build(False, "cancelled")
            return

        phase = self._build_phases[self._phase_index]
        succeeded = exit_status == QProcess.ExitStatus.NormalExit and exit_code == 0

        # Pass 1 exits 1 with the "The SDK is ready." message when game/default.xex is not extracted yet.
        if (
            phase.kind == "pass1"
            and exit_status == QProcess.ExitStatus.NormalExit
            and exit_code == 1
            and any(SDK_READY_MARKER in line for line in self._phase_output_lines)
        ):
            succeeded = True
            self._append_log("\n[Setup] SDK build finished; continuing to next step.\n")

        if not succeeded:
            tail = "\n".join(self._recent_lines) if self._recent_lines else "(no output captured)"
            log_note = f"\nFull log: {self._log_path}" if self._log_path else ""
            msg = (
                f"{phase.label} failed (exit code {exit_code}).{log_note}\n\n"
                f"Last 20 log lines:\n{tail}"
            )
            self._finish_build(False, "failed", msg)
            return

        # Phase succeeded: update tracked selections and progress.
        _, end_pct = self._phase_ranges[self._phase_index]
        self.progress_bar.setValue(int(round(end_pct)))

        if phase.kind == "extract_game":
            self.selected_game_package = None
            self.refresh_state()
        elif phase.kind == "extract_pack" and phase.pack_path is not None:
            self.selected_map_packs = [p for p in self.selected_map_packs if p != phase.pack_path]
            self.refresh_state()

        self._run_next_phase()

    def cancel_build(self) -> None:
        if not self._building or self._cancelling:
            return
        self._cancelling = True
        self.cancel_btn.setEnabled(False)
        label = "HD pack" if self._active_task == "hd" else "build"
        self.phase_label.setText(f"Cancelling {label}...")
        self._append_log(f"\n[Setup] Cancelling {label}...\n")

        if self._proc is None:
            self._finish_build(False, "cancelled")
            return

        pid = self._proc.processId()
        self._signal_process_group(pid, signal.SIGTERM)

        self._kill_timer = QTimer(self)
        self._kill_timer.setSingleShot(True)
        self._kill_timer.timeout.connect(lambda: self._force_kill_process(pid))
        self._kill_timer.start(1500)

    def _signal_process_group(self, pid: int, sig: int) -> None:
        if pid > 0:
            try:
                os.killpg(pid, sig)
                return
            except ProcessLookupError:
                return
            except OSError:
                pass
        if self._proc is not None:
            if sig == signal.SIGKILL:
                self._proc.kill()
            else:
                self._proc.terminate()

    def _force_kill_process(self, pid: int) -> None:
        if self._proc is not None and self._proc.state() != QProcess.ProcessState.NotRunning:
            self._signal_process_group(pid, signal.SIGKILL)

    def _finish_build(self, ok: bool, status_reason: str, error_msg: str = "") -> None:
        task = self._active_task or "build"
        self._building = False
        self._active_task = None
        if self._log_file is not None:
            try:
                self._log_file.flush()
                self._log_file.close()
            except OSError:
                pass
            self._log_file = None

        self._set_build_controls_enabled(True)

        if task == "hd":
            hd_count = self.hd_pack_texture_count()
            if ok:
                self.progress_bar.setValue(100)
                self.phase_label.setText(f"HD pack ready ({_texture_count_text(hd_count)}).")
                if hd_count > 0:
                    self.hd_card.set_status("done", _texture_count_text(hd_count))
                else:
                    self.hd_card.set_status("optional", "")
            elif status_reason == "cancelled":
                self.phase_label.setText("HD pack cancelled.")
                if hd_count > 0:
                    self.hd_card.set_status("done", _texture_count_text(hd_count))
                else:
                    self.hd_card.set_status("optional", "")
            else:
                self.phase_label.setText("HD pack failed.")
                self.hd_card.set_status("failed", "Failed")
                if error_msg:
                    self._show_error("HD pack failed", error_msg)

            self.refresh_state()
            self.hd_finished.emit(ok, status_reason)
            return

        if ok:
            self.progress_bar.setValue(100)
            if self._is_executable(self.game_binary_path()):
                self.phase_label.setText("Build complete.")
                self.build_card.set_status("done", "Build complete")
            else:
                self.phase_label.setText("SDK is ready. Pick your game package in Step 2, then click Build again.")
                self.build_card.set_status("todo", "SDK ready")
        elif status_reason == "cancelled":
            self.phase_label.setText("Build cancelled.")
            self.build_card.set_status("todo", "Cancelled")
        else:
            self.phase_label.setText("Build failed.")
            self.build_card.set_status("failed", "Build failed")
            if error_msg:
                self._show_error("Build failed", error_msg)

        self.refresh_state()
        self.build_finished.emit(ok, status_reason)

    def _append_log(self, text: str) -> None:
        if self._log_file is not None:
            try:
                self._log_file.write(text)
                self._log_file.flush()
            except OSError:
                pass
        cursor = self.log_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(text)
        self.log_view.setTextCursor(cursor)
        self.log_view.ensureCursorVisible()

    # --- Step 6: Play & Linux desktop entry ---
    def play_process_environment(self) -> QProcessEnvironment:
        env = QProcessEnvironment.systemEnvironment()
        if self.fullscreen_cb.isChecked():
            env.insert("ZERODAY_FULLSCREEN", "1")
        else:
            env.remove("ZERODAY_FULLSCREEN")
        if self.collect_textures_cb.isChecked():
            env.insert("ZERODAY_TEXTURE_DUMP", "1")
        else:
            env.remove("ZERODAY_TEXTURE_DUMP")
        if self.use_hd_cb.isEnabled() and self.use_hd_cb.isChecked():
            env.insert("ZERODAY_HD", "1")
        else:
            env.remove("ZERODAY_HD")
        return env

    def launch_game(self) -> bool:
        launcher = self.launcher_path()
        if not launcher.is_file():
            self._show_error("Launcher not found", f"Could not find launcher:\n{launcher}")
            return False

        proc = QProcess()
        proc.setProgram("bash")
        proc.setArguments([str(launcher)])
        proc.setWorkingDirectory(str(self.work_root))
        proc.setProcessEnvironment(self.play_process_environment())
        started, _ = proc.startDetached()
        if not started:
            self._show_error("Launch failed", f"Could not start:\n{launcher}")
            return False
        return True

    def add_to_app_menu(self) -> bool:
        desktop_path = Path.home() / ".local" / "share" / "applications" / "zeroday.desktop"
        launcher = self.launcher_path()

        if not self.suppress_dialogs:
            reply = QMessageBox.question(
                self,
                "Add to application menu",
                f"Create a desktop entry at:\n{desktop_path}\n\nPointing to:\n{launcher}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False

        try:
            desktop_path.parent.mkdir(parents=True, exist_ok=True)
            exec_cmd = f'"{launcher}"' if " " in str(launcher) else str(launcher)
            content = (
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=0 Day Attack on Earth\n"
                "Comment=Native port of 0 Day Attack on Earth\n"
                f"Exec={exec_cmd}\n"
                f"Path={self.work_root}\n"
                "Terminal=false\n"
                "Categories=Game;\n"
            )
            desktop_path.write_text(content, encoding="utf-8")
        except OSError as exc:
            self._show_error("Could not write desktop entry", f"Failed to write {desktop_path}:\n{exc}")
            return False

        self._show_info("Added to app menu", f"Wrote {desktop_path}.")
        return True

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow() and not self._building:
            self.refresh_state()
        super().changeEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._building and self._proc is not None:
            self.cancel_build()
        if self._req_worker is not None and self._req_worker.isRunning():
            self._req_worker.wait(2000)
        super().closeEvent(event)


def _install_plain_excepthook(app: QApplication) -> None:
    def _hook(exc_type, exc_value, _exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            app.quit()
            return
        QMessageBox.critical(None, "Unexpected error", f"Something went wrong:\n{exc_value}")

    sys.excepthook = _hook


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="0 Day Attack on Earth setup GUI")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run against stand-in build scripts in a temporary copy of the repo.",
    )
    parser.add_argument(
        "--dry-run-dir",
        type=Path,
        default=None,
        help="Optional directory to use for --dry-run (useful for testing resume).",
    )
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent
    app = QApplication(sys.argv[:1])
    _install_plain_excepthook(app)

    window = SetupWindow(repo_root=repo_root, dry_run=args.dry_run, dry_run_dir=args.dry_run_dir)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
