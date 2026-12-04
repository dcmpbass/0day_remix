#!/usr/bin/env python3
"""0 Day Attack on Earth HD texture pack builder v1.00.

Reads dumped guest textures (<TITLE>_<w>x<h>_<fmt>_<hash>.dds), upscales RGB with
Real-ESRGAN (via spandrel), resizes alpha with Lanczos, and writes replacement
DDS files (BC1/BC3/BGRA8 with mipmaps down to 4x4) matching the same stem.

Scale per texture: the largest of 4x/2x whose longer side stays <= --cap.
Existing outputs are skipped so interrupted runs can be resumed.
"""

import argparse
import hashlib
import io
import pathlib
import platform
import re
import sys
import time
import urllib.error
import urllib.request

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_DUMP_DIR = REPO_ROOT / "run" / "texture_dump"
DEFAULT_OUT_DIR = REPO_ROOT / "run" / "hd-pack"
DEFAULT_MODEL_DIR = REPO_ROOT / "run" / "hd-models"

MODELS = {
    4: {
        "filename": "RealESRGAN_x4plus.pth",
        "url": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth",
        "sha256": "4fa0d38905f75ac06eb49a7951b426670021be3018265fd191d2125df9d682f1",
    },
    2: {
        "filename": "RealESRGAN_x2plus.pth",
        "url": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth",
        "sha256": "49fafd45f8fd7aa8d31ab2a22d14d91b536c34494a5cfe31eb5d89c2fa266abb",
    },
}

NAME_RE = re.compile(
    r"^(?P<title>[0-9A-F]{8})_(?P<w>\d+)x(?P<h>\d+)_(?P<fmt>.+)_(?P<hash>[0-9A-F]{16})$"
)
DDS_HEADER = 128
DDSD_MIPMAPCOUNT = 0x20000
DDSCAPS_COMPLEX = 0x8
DDSCAPS_MIPMAP = 0x400000


def import_dependencies():
    """Import ML and imaging packages, printing an actionable pip command if missing."""
    missing = []
    deps = {}
    for mod_name, pkg_name in (
        ("numpy", "numpy"),
        ("PIL.Image", "pillow"),
        ("torch", "torch"),
        ("spandrel", "spandrel"),
    ):
        try:
            if mod_name == "PIL.Image":
                from PIL import Image

                deps["Image"] = Image
            elif mod_name == "spandrel":
                from spandrel import ModelLoader

                deps["ModelLoader"] = ModelLoader
            else:
                deps[mod_name] = __import__(mod_name)
        except ImportError:
            missing.append(pkg_name)
    if missing:
        req = REPO_ROOT / "requirements-hd.txt"
        print(
            f"Error: missing required Python package(s): {', '.join(missing)}",
            file=sys.stderr,
        )
        print(f"Install them with:\n  pip install -r {req}", file=sys.stderr)
        if sys.platform == "darwin" and platform.machine() == "x86_64":
            print(
                "Note: Intel macOS requires Python 3.12 or older (PyTorch ended Intel Mac wheels after 2.2.2).",
                file=sys.stderr,
            )
        sys.exit(1)
    return deps["numpy"], deps["torch"], deps["Image"], deps["ModelLoader"]


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_model(factor: int, custom_path: pathlib.Path | None) -> pathlib.Path:
    """Return a ready model path, downloading and verifying official weights if needed."""
    if custom_path is not None:
        if not custom_path.is_file():
            sys.exit(f"Error: model file not found: {custom_path}")
        return custom_path

    spec = MODELS[factor]
    DEFAULT_MODEL_DIR.mkdir(parents=True, exist_ok=True)
    target = DEFAULT_MODEL_DIR / spec["filename"]
    expected = spec["sha256"]

    if target.is_file():
        actual = sha256_file(target)
        if actual == expected:
            return target
        print(
            f"Warning: {target.name} sha256 mismatch ({actual[:12]}... != {expected[:12]}...), re-downloading.",
            file=sys.stderr,
            flush=True,
        )
        target.unlink()

    part = target.with_suffix(target.suffix + ".part")
    existing = part.stat().st_size if part.is_file() else 0

    print(f"Downloading {spec['filename']} -> {target}", flush=True)
    headers = {}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"

    req = urllib.request.Request(spec["url"], headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and existing > 0:
            # Partial file may already be complete or stale; restart cleanly if hash fails.
            if sha256_file(part) == expected:
                part.replace(target)
                return target
            part.unlink(missing_ok=True)
            existing = 0
            req = urllib.request.Request(spec["url"])
            resp = urllib.request.urlopen(req, timeout=60)
        else:
            sys.exit(f"Error: failed to download {spec['url']}: HTTP {exc.code} {exc.reason}")
    except urllib.error.URLError as exc:
        sys.exit(f"Error: failed to download {spec['url']}: {exc.reason}")

    with resp:
        status = getattr(resp, "status", 200)
        if existing > 0 and status == 206:
            mode = "ab"
            downloaded = existing
            content_length = resp.headers.get("Content-Length")
            total = existing + int(content_length) if content_length else 0
            print(f"  Resuming from {existing / (1 << 20):.1f} MiB", flush=True)
        else:
            mode = "wb"
            downloaded = 0
            content_length = resp.headers.get("Content-Length")
            total = int(content_length) if content_length else 0

        last_report = 0.0
        with open(part, mode) as out:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if now - last_report >= 1.0 or (total and downloaded >= total):
                    if total:
                        pct = 100.0 * downloaded / total
                        print(
                            f"  {downloaded / (1 << 20):.1f} / {total / (1 << 20):.1f} MiB ({pct:.0f}%)",
                            flush=True,
                        )
                    else:
                        print(f"  {downloaded / (1 << 20):.1f} MiB", flush=True)
                    last_report = now

    actual = sha256_file(part)
    if actual != expected:
        part.unlink(missing_ok=True)
        sys.exit(
            f"Error: SHA-256 verification failed for {spec['filename']}:\n"
            f"  expected: {expected}\n"
            f"  got:      {actual}"
        )
    part.replace(target)
    print(f"Verified {spec['filename']} (sha256 {actual[:12]}...)", flush=True)
    return target


def select_device(torch, requested: str | None) -> str:
    mps_backend = getattr(torch.backends, "mps", None)
    mps_ok = mps_backend is not None and mps_backend.is_available()
    cuda_ok = torch.cuda.is_available()

    if requested:
        dev = requested.lower()
        if dev.startswith("cuda") and not cuda_ok:
            sys.exit("Error: --device cuda requested, but CUDA is not available.")
        if dev == "mps" and not mps_ok:
            sys.exit("Error: --device mps requested, but Apple MPS is not available.")
        return dev

    if cuda_ok:
        return "cuda"
    if mps_ok:
        return "mps"
    return "cpu"


def format_duration(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m {sec:02d}s"
    if m:
        return f"{m}m {sec:02d}s"
    return f"{sec}s"


def upscale_rgb(torch, model, rgb, tile: int, pad: int, device: str):
    """rgb: HxWx3 uint8 -> (H*s)x(W*s)x3 uint8, tiled to bound memory."""
    s = model.scale
    h, w, _ = rgb.shape
    src = torch.from_numpy(rgb).permute(2, 0, 1).float().div_(255).unsqueeze(0)
    out = torch.zeros(1, 3, h * s, w * s)
    for y in range(0, h, tile):
        for x in range(0, w, tile):
            y0, x0 = max(y - pad, 0), max(x - pad, 0)
            y1, x1 = min(y + tile + pad, h), min(x + tile + pad, w)
            patch = src[:, :, y0:y1, x0:x1].to(device)
            with torch.inference_mode():
                res = model(patch).to("cpu")
            ty, tx = (y - y0) * s, (x - x0) * s
            th, tw = (min(y + tile, h) - y) * s, (min(x + tile, w) - x) * s
            out[:, :, y * s : y * s + th, x * s : x * s + tw] = res[
                :, :, ty : ty + th, tx : tx + tw
            ]
    return out.clamp_(0, 1).mul_(255).round_().byte()[0].permute(1, 2, 0).numpy()


def encode_level(img, pixel_format: str) -> bytes:
    buf = io.BytesIO()
    if pixel_format == "RGBA":
        img.save(buf, "DDS")
    else:
        img.save(buf, "DDS", pixel_format=pixel_format)
    return buf.getvalue()


def write_dds(Image, path: pathlib.Path, img, pixel_format: str) -> int:
    """Write a DDS with a full mip chain down to 4x4, built by Lanczos from the top level."""
    levels = []
    w, h = img.size
    while True:
        level_img = img if (w, h) == img.size else img.resize((w, h), Image.LANCZOS)
        levels.append(encode_level(level_img, pixel_format))
        if min(w, h) <= 4:
            break
        w, h = max(w // 2, 1), max(h // 2, 1)

    header = bytearray(levels[0][:DDS_HEADER])
    if header[84:88] == b"DX10":
        raise RuntimeError("unexpected DX10 header from Pillow DDS encoder")
    flags = int.from_bytes(header[8:12], "little") | DDSD_MIPMAPCOUNT
    caps = int.from_bytes(header[108:112], "little") | DDSCAPS_COMPLEX | DDSCAPS_MIPMAP
    header[8:12] = flags.to_bytes(4, "little")
    header[28:32] = len(levels).to_bytes(4, "little")
    header[108:112] = caps.to_bytes(4, "little")

    tmp = path.with_suffix(".dds.tmp")
    with open(tmp, "wb") as f:
        f.write(header)
        for lv in levels:
            f.write(lv[DDS_HEADER:])
    tmp.replace(path)
    return len(levels)


def parse_args():
    ap = argparse.ArgumentParser(
        description="Build a local HD texture pack from dumped game textures using Real-ESRGAN."
    )
    ap.add_argument(
        "--dump",
        type=pathlib.Path,
        default=DEFAULT_DUMP_DIR,
        help=f"directory of dumped .dds textures (default: {DEFAULT_DUMP_DIR})",
    )
    ap.add_argument(
        "--out",
        type=pathlib.Path,
        default=DEFAULT_OUT_DIR,
        help=f"output directory for replacement .dds files (default: {DEFAULT_OUT_DIR})",
    )
    ap.add_argument(
        "--model4",
        type=pathlib.Path,
        default=None,
        help="path to 4x model weights (default: auto-download RealESRGAN_x4plus.pth)",
    )
    ap.add_argument(
        "--model2",
        type=pathlib.Path,
        default=None,
        help="path to 2x model weights (default: auto-download RealESRGAN_x2plus.pth)",
    )
    ap.add_argument(
        "--device",
        type=str,
        default=None,
        help="inference device override: cuda, mps, or cpu (default: auto)",
    )
    ap.add_argument(
        "--cap",
        type=int,
        default=2048,
        help="maximum output texture dimension in pixels (default: 2048)",
    )
    ap.add_argument(
        "--threads",
        type=int,
        default=4,
        help="CPU threads for PyTorch (default: 4)",
    )
    ap.add_argument(
        "--tile",
        type=int,
        default=256,
        help="tile size in input pixels (default: 256)",
    )
    ap.add_argument(
        "--pad",
        type=int,
        default=16,
        help="tile overlap padding in input pixels (default: 16)",
    )
    ap.add_argument(
        "--limit",
        type=int,
        default=0,
        help="stop after N textures (0 = all)",
    )
    return ap.parse_args()


def main() -> int:
    args = parse_args()

    if not args.dump.exists():
        print(
            f"Error: dump folder does not exist: {args.dump}\n"
            "Play with texture dumping on first (ZERODAY_TEXTURE_DUMP=1) to collect textures.",
            file=sys.stderr,
        )
        return 1
    if not args.dump.is_dir():
        print(f"Error: dump path is not a directory: {args.dump}", file=sys.stderr)
        return 1

    dds_files = sorted(args.dump.glob("*.dds"))
    if not dds_files:
        print(
            f"Error: no .dds textures found in {args.dump}\n"
            "Play with texture dumping on first (ZERODAY_TEXTURE_DUMP=1) to collect textures.",
            file=sys.stderr,
        )
        return 1

    np, torch, Image, ModelLoader = import_dependencies()
    device = select_device(torch, args.device)
    if args.threads > 0:
        torch.set_num_threads(args.threads)

    work = []
    skipped_existing = 0
    skipped_cap = 0
    skipped_name = 0
    for src in dds_files:
        m = NAME_RE.match(src.stem)
        if not m:
            skipped_name += 1
            print(f"skip {src.name}: unrecognized dump filename", flush=True)
            continue
        w, h, fmt = int(m["w"]), int(m["h"]), m["fmt"]
        factor = next((f for f in (4, 2) if max(w, h) * f <= args.cap), 1)
        if factor == 1:
            skipped_cap += 1
            continue
        dst = args.out / f"{src.stem}.dds"
        if dst.exists():
            skipped_existing += 1
            continue
        work.append((src, dst, w, h, fmt, factor))

    if args.limit > 0:
        work = work[: args.limit]

    print(
        f"Device: {device} | Found {len(dds_files)} dumps "
        f"({len(work)} to upscale, {skipped_existing} already done, "
        f"{skipped_cap} at/above --cap {args.cap}"
        + (f", {skipped_name} skipped" if skipped_name else "")
        + ")",
        flush=True,
    )
    if not work:
        print("Nothing to do.", flush=True)
        return 0

    args.out.mkdir(parents=True, exist_ok=True)
    needed_factors = sorted({item[5] for item in work})
    model_paths = {
        factor: ensure_model(factor, args.model4 if factor == 4 else args.model2)
        for factor in needed_factors
    }

    models = {}
    loader = ModelLoader()
    done = 0
    total = len(work)
    elapsed_work = 0.0

    for src, dst, w, h, fmt, factor in work:
        t0 = time.monotonic()
        try:
            with Image.open(src) as opened:
                img = opened.convert("RGBA")
        except OSError as exc:
            print(f"skip {src.name}: failed to open ({exc})", file=sys.stderr, flush=True)
            continue
        if img.size != (w, h):
            print(f"skip {src.name}: size {img.size} != {w}x{h}", flush=True)
            continue

        if factor not in models:
            print(f"Loading x{factor} model ({model_paths[factor].name}) on {device}...", flush=True)
            model = loader.load_from_file(str(model_paths[factor])).eval().to(device)
            if model.scale != factor:
                sys.exit(
                    f"Error: model {model_paths[factor]} has scale {model.scale}, expected {factor}"
                )
            models[factor] = model
            t0 = time.monotonic()  # exclude one-time model load from per-texture ETA

        arr = np.asarray(img)
        rgb = upscale_rgb(
            torch, models[factor], np.ascontiguousarray(arr[:, :, :3]), args.tile, args.pad, device
        )
        alpha = img.getchannel("A")
        has_alpha = alpha.getextrema()[0] < 255
        out = Image.fromarray(rgb, "RGB").convert("RGBA")
        out.putalpha(alpha.resize(out.size, Image.LANCZOS) if has_alpha else 255)

        if fmt.endswith("8_8_8_8"):
            pf = "RGBA"
        elif fmt.endswith("DXT1") and not has_alpha:
            pf = "DXT1"
        else:
            pf = "DXT5"

        mips = write_dds(Image, dst, out, pf)
        dt = time.monotonic() - t0
        done += 1
        elapsed_work += dt
        remaining = total - done
        eta_str = format_duration((elapsed_work / done) * remaining) if remaining else "0s"
        print(
            f"[{done}/{total}] {src.stem} {w}x{h} -> {w * factor}x{h * factor} "
            f"(x{factor} {pf} mips={mips}) {dt:.1f}s | ETA {eta_str}",
            flush=True,
        )

    print(
        f"Done: upscaled {done} texture(s) into {args.out} in {format_duration(elapsed_work)}.",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
