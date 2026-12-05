# 0 Day Attack on Earth: native port

An unofficial native macOS and Linux build of the Xbox 360 Live Arcade game *0 Day Attack on Earth*. It uses [ReXGlue](https://github.com/rexglue/rexglue-sdk), which recompiles the game's PowerPC code into C++ ahead of time, so the game runs natively instead of under an emulator.

**This repository contains no game code or data.** You need your own legally obtained copy of the game. The build turns your copy into a native executable on your machine.

## Status
Work in progress.
- **Works:** boots through the title screen and menus into live gameplay. It targets 60 fps (the original runs at 30); on a desktop GPU (tested on an RTX 3090) it runs between 45 and 60 fps in gameplay. Slower GPUs, such as those in Intel Macs, run lower. The game's timers run on real time, so the frame rate never changes the game speed.
- **Platforms:** Intel Mac (via MoltenVK) and Linux x86_64 (Vulkan).
- **Controllers:** Xbox and PlayStation pads through SDL, with the SDL community controller database included.
- **Map packs:** the London and Night Missions add-ons load if you own them (see below).
- **Not done yet:** Title Update 2, and long stability testing on real hardware setups.

## Requirements
**Both platforms:** CMake 3.25+, Ninja, Python 3, git, and your own copy of the game (the XBLA package for title 584109B7).

**Supported game version:** the original release of title 584109B7. The build checks your `default.xex` and refuses any other version:
```
SHA-256 920b962712e7cd17c271e6882b5b3768a32fdb230abdaf669ea7e2433db6d131  default.xex
```
Title Update 2 is not supported yet. If `game/` holds a `default.xexp` (the title update patch), the build asks you to move it out.

**macOS:** an Intel Mac with Xcode Command Line Tools and the [Vulkan SDK](https://vulkan.lunarg.com/) (it provides MoltenVK).

**Linux:** Clang 20 or newer and **lld 20.x exactly** (lld 21 and newer break C++ exception unwinding in this SDK), a Vulkan driver, and the X11/Wayland/audio development packages. On Ubuntu 26.04:
```
sudo apt install git cmake ninja-build python3 pkg-config clang-20 lld-20 g++ \
  libx11-xcb-dev libx11-dev libxext-dev libxcursor-dev libxfixes-dev libxi-dev libxrandr-dev libxss-dev libxtst-dev \
  libwayland-dev libwayland-bin wayland-protocols libxkbcommon-dev libdecor-0-dev \
  libasound2-dev libpulse-dev libpipewire-0.3-dev libudev-dev libdbus-1-dev libvulkan1
```
On older Ubuntu or Debian releases, the clang-20 and lld-20 packages are available from [apt.llvm.org](https://apt.llvm.org/). Otherwise download LLVM 20.1 from the LLVM releases page and point the build at its linker with `REX_LLD=/path/to/ld.lld`. `CC` and `CXX` can be overridden the same way. On both platforms `JOBS=<n>` limits the number of parallel build jobs.

## Setup
### Easy setup
The setup app checks the requirements, takes your game package and optional map packs, builds the game, and starts it:
- **macOS:** double-click `Setup 0 Day.command`.
- **Linux:** run `./setup.sh`.

On first run it creates `.venv-setup/` inside this folder and installs PySide6 there (about 370 MB on disk, one time). It can also build an optional HD texture pack from textures collected while you play. The steps below do the same by hand.

### Manual setup
1. Build. The first run builds the ReXGlue SDK, then stops and tells you how to extract the game:
   - **macOS:** `source ~/VulkanSDK/<version>/setup-env.sh`, then `scripts/build_mac.sh`
   - **Linux:** `scripts/build_linux.sh`
2. Extract your game package into `game/`, so that `game/default.xex` exists:
   ```
   sdk/bin/rexglue vfs dump <your 584109B7 package> game
   ```
   If you already have the game extracted somewhere else, `game` can be a symlink to that folder (link the whole folder, not just `default.xex`).
3. Run the build script again. It generates the recompiled code from your copy and builds the game into `zeroday/out/build/<platform>/`.
   After you update this repository, run the build script again: when `sdk-patches/` changed, it rebuilds the SDK from scratch first.
4. Play: double-click `Play 0 Day.command` on macOS, or run `./play.sh` on Linux. Saves and logs go to `run/`. `ZERODAY_FULLSCREEN=1` starts fullscreen.

### Map packs (optional)
Extract each add-on package you own into the game's content folder, named after the package file:
```
sdk/bin/rexglue vfs dump <package file> run/user/0000000000000000/584109B7/00000002/<package file name>
```

### HD textures (optional)
You can upscale textures from your own game into a local HD texture pack:
1. Play with `ZERODAY_TEXTURE_DUMP=1` to collect textures you see into `run/texture_dump/` (play each stage you want in HD once).
2. Install the upscaler dependencies (on Intel Macs this needs Python 3.12 or older, because PyTorch 2.2 is the last release for them):
   ```
   pip install -r requirements-hd.txt
   ```
3. Build the pack into `run/hd-pack/`:
   ```
   python3 tools/make_hd_pack.py
   ```
4. Play with `ZERODAY_HD=1` to use the pack.

Without an NVIDIA GPU or Apple Silicon, upscaling runs on the CPU and takes from tens of seconds to a few minutes per texture. Real-ESRGAN models are BSD-3-Clause and download automatically. The pack is made from your own game and must not be shared.

## Testing aids
- `ZERODAY_PAD_SCRIPT=<file>` plays back a scripted controller (see `zeroday/pad/pad-start.txt` for the format).
- `ZERODAY_FRAME_DUMP=<folder>` saves a PNG of the game screen every 10 seconds, up to 40 of them. `ZERODAY_FRAME_DUMP_SECS` and `ZERODAY_FRAME_DUMP_MAX` change both limits.

Use absolute paths for both: the launchers change into the build folder before starting the game.

## Layout
| Path | What's in it |
|---|---|
| `zeroday/` | The game project: recompiler configuration (extra function starts, jump tables, exception handlers) and host code (`src/`). |
| `sdk-patches/` | Fixes applied on top of ReXGlue at the pinned commit. |
| `scripts/` | Build scripts for macOS and Linux. |
| `third_party/` | The SDL community controller database. |
| `Play 0 Day.command`, `play.sh` | Launchers for macOS and Linux. |

## License
- **This project's own files:** MIT, see `LICENSE`.
- **`sdk-patches/`:** these modify ReXGlue, so they stay under ReXGlue's BSD-3-Clause license, see `sdk-patches/LICENSE`.
- **ReXGlue itself** (downloaded by the build scripts, not stored here): its libraries are BSD-3-Clause; the `rexglue` command-line tool is GPL-2.0-or-later because it includes the GNU binutils PowerPC disassembler. The game executable does not link that tool.
- **`third_party/sdl-gamecontrollerdb/`:** zlib license, see the `LICENSE` file next to it.
- **Third-party libraries** built with the SDK: see `NOTICE`.
- **The game:** *0 Day Attack on Earth* and all of its code, art and audio belong to their respective owners. This project is not affiliated with or endorsed by them.
