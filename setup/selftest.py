#!/usr/bin/env python3
# selftest.py v1.01 — add HD textures step checks (empty/seeded, dry-run upscale, Play env, cancel, screenshots). v1.00 — Offscreen self-test for setup/zeroday_setup.py (requirements, dry-run a->d, cancel, resume).
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from zeroday_setup import (  # noqa: E402
    HD_DRYRUN_SEED_FILES,
    MAP_PACK_DEST_REL,
    SetupWindow,
    check_hd_python_compat,
)


def wait_for_signal(signal, timeout_ms: int = 20000) -> tuple[bool, tuple]:
    loop = QEventLoop()
    result: list[tuple] = []
    timed_out = False

    def on_signal(*args) -> None:
        result.append(args)
        loop.quit()

    def on_timeout() -> None:
        nonlocal timed_out
        timed_out = True
        loop.quit()

    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(on_timeout)
    signal.connect(on_signal)
    timer.start(timeout_ms)
    loop.exec()
    timer.stop()
    try:
        signal.disconnect(on_signal)
    except RuntimeError:
        pass
    return (not timed_out), (result[0] if result else ())


def grab_window(window: SetupWindow, dest: Path) -> None:
    QApplication.processEvents()
    dest.parent.mkdir(parents=True, exist_ok=True)
    pixmap = window.grab()
    assert not pixmap.isNull(), f"QWidget.grab() returned null pixmap for {dest}"
    assert pixmap.save(str(dest)), f"Failed to save screenshot to {dest}"
    print(f"  [shot] saved {dest} ({pixmap.width()}x{pixmap.height()})")


def run_selftest(shots_dir: Path | None) -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    tmp_base = Path(tempfile.mkdtemp(prefix="zeroday-selftest-"))
    old_delay = os.environ.get("ZERODAY_DRYRUN_STEP_DELAY")

    try:
        fake_pkg = tmp_base / "584109B7_FAKE_PACKAGE"
        fake_pkg.write_bytes(b"FAKE-XBLA-PACKAGE")
        fake_pack = tmp_base / "584109B7_LONDON_PACK"
        fake_pack.write_bytes(b"FAKE-MAP-PACK")

        dryrun_full = tmp_base / "dryrun_full"
        dryrun_link = tmp_base / "dryrun_link"
        dryrun_cancel = tmp_base / "dryrun_cancel"
        dryrun_hd = tmp_base / "dryrun_hd"
        dryrun_hd_cancel = tmp_base / "dryrun_hd_cancel"

        # 1. Start window & verify requirements check
        print("[1/7] Requirements check...")
        os.environ["ZERODAY_DRYRUN_STEP_DELAY"] = "0.03"
        win = SetupWindow(
            repo_root=REPO_ROOT,
            dry_run=True,
            dry_run_dir=dryrun_full,
            suppress_dialogs=True,
        )
        win.show()
        ok_req, _ = wait_for_signal(win.requirements_checked, timeout_ms=15000)
        assert ok_req, "Requirements check timed out"
        assert len(win.requirements_items) >= 4, "Expected at least 4 requirement checks"
        for item in win.requirements_items:
            tag = "OK" if item.ok else "MISSING"
            extra = item.detail if item.ok else f"{item.detail} ({item.hint})"
            print(f"  - {item.name}: {tag} — {extra}")
        assert win.game_card.status == "todo"
        assert win.build_card.status == "todo"
        assert not win.play_btn.isEnabled()

        if shots_dir is not None:
            grab_window(win, shots_dir / "start.png")

        # 2. Full dry-run build (a -> b -> c -> d) + progress reaches 100%
        print("[2/7] Dry-run build (pass 1 -> vfs dump game -> pass 2 -> map pack)...")
        win.set_game_package(fake_pkg)
        win.add_map_packs([fake_pack])

        mid_shot_done = False

        def on_progress(val: int) -> None:
            nonlocal mid_shot_done
            if shots_dir is not None and not mid_shot_done and val >= 62:
                mid_shot_done = True
                grab_window(win, shots_dir / "mid_build.png")

        win.progress_bar.valueChanged.connect(on_progress)
        started = win.start_build()
        assert started, "start_build() returned False"
        assert not win.make_hd_btn.isEnabled(), "Make HD pack must be disabled while a build is running"
        assert win.hd_reason_label.text().strip(), "Expected disabled reason while build is running"
        ok_wait, build_args = wait_for_signal(win.build_finished, timeout_ms=30000)
        assert ok_wait, "Dry-run build timed out"
        build_ok, build_reason = build_args
        assert build_ok and build_reason == "complete", f"Unexpected build result: {build_args} ({win.last_error_text})"
        assert win.progress_bar.value() == 100, f"Expected progress 100, got {win.progress_bar.value()}"

        if shots_dir is not None:
            assert mid_shot_done, "Did not capture mid-build screenshot during pass 2"
            grab_window(win, shots_dir / "done.png")

        assert (dryrun_full / "sdk" / "bin" / "rexglue").is_file(), "Missing dry-run rexglue"
        assert (dryrun_full / "game" / "default.xex").is_file(), "Missing dry-run game/default.xex"
        assert win.game_binary_path().is_file(), "Missing dry-run zeroday binary"
        pack_dest = dryrun_full / MAP_PACK_DEST_REL / fake_pack.name
        assert pack_dest.is_dir(), f"Missing extracted map pack at {pack_dest}"
        assert fake_pack.name in win.installed_map_packs(), "Installed map pack not detected"
        assert win.game_card.status == "done"
        assert win.packs_card.status == "done"
        assert win.build_card.status == "done"
        assert win.play_card.status == "done"
        assert win.play_btn.isEnabled()

        log_files = list((dryrun_full / "run" / "logs").glob("setup-*.log"))
        assert log_files, "No setup log file written"
        log_text = log_files[0].read_text(encoding="utf-8")
        assert "The SDK is ready." in log_text, "Pass 1 marker missing from log"
        assert "rexglue vfs dump" in log_text, "vfs dump missing from log"
        assert "Built " in log_text, "Pass 2 completion missing from log"
        print(f"  - Full dry-run passed (progress={win.progress_bar.value()}%, log={log_files[0].name})")
        win.close()

        # 3. Resume detection after restart on the same dry-run folder
        print("[3/7] Resume detection after restart...")
        win_resume = SetupWindow(
            repo_root=REPO_ROOT,
            dry_run=True,
            dry_run_dir=dryrun_full,
            suppress_dialogs=True,
        )
        ok_req2, _ = wait_for_signal(win_resume.requirements_checked, timeout_ms=15000)
        assert ok_req2, "Resume requirements check timed out"
        assert win_resume.game_card.status == "done", f"Resume game status: {win_resume.game_card.status}"
        assert win_resume.packs_card.status == "done", f"Resume packs status: {win_resume.packs_card.status}"
        assert win_resume.build_card.status == "done", f"Resume build status: {win_resume.build_card.status}"
        assert win_resume.play_card.status == "done", f"Resume play status: {win_resume.play_card.status}"
        assert win_resume.progress_bar.value() == 100
        assert win_resume.play_btn.isEnabled()
        print("  - Resume detection marked steps 2, 3, 4, 6 done and enabled Play")
        win_resume.close()

        # 4. Already-extracted folder symlink check
        print("[4/7] Already-extracted game folder symlink check...")
        win_link = SetupWindow(
            repo_root=REPO_ROOT,
            dry_run=True,
            dry_run_dir=dryrun_link,
            suppress_dialogs=True,
        )
        wait_for_signal(win_link.requirements_checked, timeout_ms=15000)
        bad_dir = tmp_base / "empty_dir"
        bad_dir.mkdir()
        assert win_link.link_extracted_game_folder(bad_dir) is False, "Should reject folder without default.xex"

        good_dir = tmp_base / "extracted_game"
        good_dir.mkdir()
        (good_dir / "default.xex").write_bytes(b"")
        assert win_link.link_extracted_game_folder(good_dir) is True, "Should accept folder with default.xex"
        assert (dryrun_link / "game").is_symlink(), "game should be a symlink"
        assert (dryrun_link / "game" / "default.xex").is_file()
        assert win_link.game_card.status == "done"
        print("  - Symlink validation passed")
        win_link.close()

        # 5. Cancel in the middle of pass 2 stops within 5 s
        print("[5/7] Cancel mid-pass-2 test...")
        os.environ["ZERODAY_DRYRUN_STEP_DELAY"] = "0.08"
        win_cancel = SetupWindow(
            repo_root=REPO_ROOT,
            dry_run=True,
            dry_run_dir=dryrun_cancel,
            suppress_dialogs=True,
        )
        wait_for_signal(win_cancel.requirements_checked, timeout_ms=15000)
        win_cancel.set_game_package(fake_pkg)

        cancel_requested_at: float | None = None

        def maybe_cancel(val: int) -> None:
            nonlocal cancel_requested_at
            if (
                cancel_requested_at is None
                and 0 <= win_cancel._phase_index < len(win_cancel._build_phases)
                and win_cancel._build_phases[win_cancel._phase_index].kind == "pass2"
                and val >= 60
            ):
                cancel_requested_at = time.monotonic()
                win_cancel.cancel_build()

        win_cancel.progress_bar.valueChanged.connect(maybe_cancel)
        assert win_cancel.start_build() is True
        ok_cancel_wait, cancel_args = wait_for_signal(win_cancel.build_finished, timeout_ms=30000)
        assert ok_cancel_wait, "Cancel test timed out"
        assert cancel_requested_at is not None, "Cancel was never triggered during pass 2"
        elapsed = time.monotonic() - cancel_requested_at
        cancel_ok, cancel_reason = cancel_args
        assert cancel_ok is False and cancel_reason == "cancelled", f"Unexpected cancel result: {cancel_args}"
        assert elapsed < 5.0, f"Cancel took too long: {elapsed:.2f}s (limit 5.0s)"
        assert not win_cancel.game_binary_path().exists(), "Game binary should not exist after mid-pass-2 cancel"
        print(f"  - Cancel during pass 2 stopped cleanly in {elapsed:.3f}s")
        win_cancel.close()

        # 6. HD textures step: empty -> seeded -> dry-run upscale -> Use HD pack & Play env
        print("[6/7] HD textures step (empty, seeded, dry-run upscale, Play env)...")
        os.environ["ZERODAY_DRYRUN_STEP_DELAY"] = "0.12"
        win_hd = SetupWindow(
            repo_root=REPO_ROOT,
            dry_run=True,
            dry_run_dir=dryrun_hd,
            suppress_dialogs=True,
        )
        win_hd.show()
        ok_req_hd, _ = wait_for_signal(win_hd.requirements_checked, timeout_ms=15000)
        assert ok_req_hd, "HD window requirements check timed out"

        # Dry-run seeds 3 placeholder .dds files; clear them first to test empty state.
        assert win_hd.collected_texture_count() == 3, f"Expected 3 seeded dumps, got {win_hd.collected_texture_count()}"
        for dds in win_hd.texture_dump_dir().glob("*.dds"):
            dds.unlink()
        win_hd.refresh_state()

        assert win_hd.collected_texture_count() == 0
        assert not win_hd.make_hd_btn.isEnabled(), "Make HD pack must be disabled with no collected textures"
        assert win_hd.hd_reason_label.text().strip(), "Expected a short disabled reason with no dumps"
        assert not win_hd.use_hd_cb.isEnabled(), "Use HD pack must be disabled before pack exists"
        assert win_hd.hd_card.status == "optional"
        assert win_hd.hd_card.badge.text() == "Optional"

        # Seed 3 placeholder .dds files and verify HD step becomes enabled.
        for name in HD_DRYRUN_SEED_FILES:
            (win_hd.texture_dump_dir() / name).write_bytes(b"")
        win_hd.refresh_state()
        assert win_hd.collected_texture_count() == 3
        assert win_hd.make_hd_btn.isEnabled(), "Make HD pack should be enabled after seeding dumps"
        assert "3 textures" in win_hd.collected_count_label.text()
        assert not win_hd.use_hd_cb.isEnabled()

        if shots_dir is not None:
            grab_window(win_hd, shots_dir / "hd-before.png")

        hd_mid_shot_done = False

        def on_hd_progress(val: int) -> None:
            nonlocal hd_mid_shot_done
            if (
                shots_dir is not None
                and not hd_mid_shot_done
                and 0 <= win_hd._phase_index < len(win_hd._build_phases)
                and win_hd._build_phases[win_hd._phase_index].kind == "hd_upscale"
                and 25 <= val < 100
            ):
                hd_mid_shot_done = True
                grab_window(win_hd, shots_dir / "hd-during.png")

        win_hd.progress_bar.valueChanged.connect(on_hd_progress)
        assert win_hd.start_hd_pack() is True, "start_hd_pack() returned False"
        assert not win_hd.make_hd_btn.isEnabled()
        assert win_hd.cancel_btn.isEnabled()
        assert win_hd.hd_card.status == "running"

        ok_hd_wait, hd_args = wait_for_signal(win_hd.hd_finished, timeout_ms=30000)
        assert ok_hd_wait, "Dry-run Make HD pack timed out"
        hd_ok, hd_reason = hd_args
        assert hd_ok and hd_reason == "complete", f"Unexpected HD pack result: {hd_args} ({win_hd.last_error_text})"
        assert win_hd.progress_bar.value() == 100, f"Expected progress 100, got {win_hd.progress_bar.value()}"
        assert win_hd.hd_venv_python().is_file(), "Missing dry-run .venv-hd/bin/python"
        assert win_hd._hd_venv_has_torch(), "Dry-run .venv-hd should report torch installed after pip phase"
        assert win_hd.hd_pack_texture_count() == 3, f"Expected 3 HD textures, got {win_hd.hd_pack_texture_count()}"
        assert win_hd.use_hd_cb.isEnabled(), "Use HD pack checkbox should be enabled after upscale"
        assert "3 textures" in win_hd.hd_pack_count_label.text()
        assert win_hd.hd_card.status == "done"
        assert "3 textures" in win_hd.hd_card.summary_label.text()

        hd_logs = list((dryrun_hd / "run" / "logs").glob("hd-pack-*.log"))
        assert hd_logs, "No hd-pack log file written"
        hd_log_text = hd_logs[0].read_text(encoding="utf-8")
        assert "about 1 GB" in hd_log_text, "Expected ~1 GB download notice in log"
        assert "[1/3]" in hd_log_text and "[3/3]" in hd_log_text, "Expected [1/3]..[3/3] progress lines in log"

        # Check Play environment variables without launching anything.
        win_hd.collect_textures_cb.setChecked(False)
        win_hd.use_hd_cb.setChecked(False)
        env0 = win_hd.play_process_environment()
        assert not env0.contains("ZERODAY_TEXTURE_DUMP")
        assert not env0.contains("ZERODAY_HD")

        win_hd.collect_textures_cb.setChecked(True)
        env1 = win_hd.play_process_environment()
        assert env1.value("ZERODAY_TEXTURE_DUMP") == "1"
        assert not env1.contains("ZERODAY_HD")

        win_hd.use_hd_cb.setChecked(True)
        env2 = win_hd.play_process_environment()
        assert env2.value("ZERODAY_TEXTURE_DUMP") == "1"
        assert env2.value("ZERODAY_HD") == "1"

        win_hd.collect_textures_cb.setChecked(False)
        env3 = win_hd.play_process_environment()
        assert not env3.contains("ZERODAY_TEXTURE_DUMP")
        assert env3.value("ZERODAY_HD") == "1"

        # Verify Intel macOS Python > 3.12 compatibility guard.
        compat_bad, compat_msg = check_hd_python_compat(True, "x86_64", (3, 13))
        assert not compat_bad and "3.12" in compat_msg and "PyTorch 2.2" in compat_msg
        compat_ok_mac, _ = check_hd_python_compat(True, "x86_64", (3, 12))
        assert compat_ok_mac
        compat_ok_linux, _ = check_hd_python_compat(False, "x86_64", (3, 14))
        assert compat_ok_linux

        if shots_dir is not None:
            assert hd_mid_shot_done, "Did not capture mid-upscale screenshot (hd-during.png)"
            grab_window(win_hd, shots_dir / "hd-done.png")

        print(
            f"  - HD pack dry-run passed (progress={win_hd.progress_bar.value()}%, "
            f"pack={win_hd.hd_pack_texture_count()} textures, Play env verified)"
        )
        win_hd.close()

        # 7. Cancel during fake HD upscale stops within 5 s
        print("[7/7] Cancel mid-HD-upscale test...")
        os.environ["ZERODAY_DRYRUN_STEP_DELAY"] = "0.2"
        win_hd_cancel = SetupWindow(
            repo_root=REPO_ROOT,
            dry_run=True,
            dry_run_dir=dryrun_hd_cancel,
            suppress_dialogs=True,
        )
        wait_for_signal(win_hd_cancel.requirements_checked, timeout_ms=15000)

        hd_cancel_at: float | None = None

        def maybe_cancel_hd(val: int) -> None:
            nonlocal hd_cancel_at
            if (
                hd_cancel_at is None
                and 0 <= win_hd_cancel._phase_index < len(win_hd_cancel._build_phases)
                and win_hd_cancel._build_phases[win_hd_cancel._phase_index].kind == "hd_upscale"
                and val >= 35
            ):
                hd_cancel_at = time.monotonic()
                win_hd_cancel.cancel_build()

        win_hd_cancel.progress_bar.valueChanged.connect(maybe_cancel_hd)
        assert win_hd_cancel.start_hd_pack() is True
        ok_hd_cancel, hd_cancel_args = wait_for_signal(win_hd_cancel.hd_finished, timeout_ms=30000)
        assert ok_hd_cancel, "HD cancel test timed out"
        assert hd_cancel_at is not None, "Cancel was never triggered during hd_upscale"
        hd_elapsed = time.monotonic() - hd_cancel_at
        hd_cancel_ok, hd_cancel_reason = hd_cancel_args
        assert hd_cancel_ok is False and hd_cancel_reason == "cancelled", f"Unexpected HD cancel result: {hd_cancel_args}"
        assert hd_elapsed < 5.0, f"HD cancel took too long: {hd_elapsed:.2f}s (limit 5.0s)"
        assert win_hd_cancel.hd_pack_texture_count() < 3, "HD upscale should have stopped before finishing all 3 textures"
        print(f"  - Cancel during HD upscale stopped cleanly in {hd_elapsed:.3f}s")
        win_hd_cancel.close()

        # Verify real repo was never touched
        for forbidden in (
            REPO_ROOT / "game",
            REPO_ROOT / "sdk",
            REPO_ROOT / "run",
            REPO_ROOT / "zeroday" / "out",
            REPO_ROOT / ".venv-hd",
        ):
            assert not forbidden.exists(), f"Real repo was modified: {forbidden} exists!"

        print("SELFTEST PASS")
        return 0
    finally:
        if old_delay is None:
            os.environ.pop("ZERODAY_DRYRUN_STEP_DELAY", None)
        else:
            os.environ["ZERODAY_DRYRUN_STEP_DELAY"] = old_delay
        shutil.rmtree(tmp_base, ignore_errors=True)
        app.processEvents()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offscreen self-test for zeroday_setup.py")
    parser.add_argument(
        "--shots-dir",
        type=Path,
        default=None,
        help="Optional directory to save setup and HD step screenshots.",
    )
    args = parser.parse_args(argv)
    return run_selftest(args.shots_dir)


if __name__ == "__main__":
    raise SystemExit(main())
