#!/usr/bin/env python3
"""Desktop GUI entry point for Azur Promilia Kibo Auto-Organizer.

Launches a native lightweight WebView2 desktop window (via pywebview) backed by
the local 127.0.0.1 HTTP bridge. Automatically minimizes when scanning/selecting
in-game and restores when finished or stopped via F12.

Supports:
  - Normal desktop GUI launch (default)
  - `--browser` mode (opens in default web browser)
  - `--smoke-test` (headless frozen-exe self-check for build & CI verification)
"""

from __future__ import annotations

import argparse
import io
import os
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.app_service import KiboOrganizerService
from src.capture import enable_dpi_awareness, is_running_as_admin, relaunch_as_admin
from src.paths import APP_VERSION, get_app_dir, get_runs_dir, get_user_rules_path, is_frozen
from src.ui_server import LocalUIServer


def _ensure_stdio_for_windowed_exe() -> None:
    """In PyInstaller console=False builds, sys.stdout/stderr are None.

    Redirect them to `runs/gui.log` so print() calls and third-party libraries
    never fail with AttributeError and startup issues remain diagnosable.
    Also ensure UTF-8 encoding on non-UTF8 consoles (e.g. English Windows cp1252).
    """
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        runs_dir = get_runs_dir()
        runs_dir.mkdir(parents=True, exist_ok=True)
        log_fp = runs_dir / "gui.log"
        stream = open(log_fp, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream
    except Exception:
        import os

        devnull = open(os.devnull, "w", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = devnull
        if sys.stderr is None:
            sys.stderr = devnull


def _run_smoke_test(clean_after: bool = False, out_file: str = "") -> int:
    """Headless end-to-end verification of frozen portable executable."""
    import json
    import numpy as np

    user_rules_existed = get_user_rules_path().exists()
    runs_existed = get_runs_dir().exists()

    svc = KiboOrganizerService()
    env = svc.get_environment_status()
    assert env["catalog_codex_count"] == 215, f"Expected 215 codex kibos, got {env['catalog_codex_count']}"
    assert env["active_preset"] == "plan2", f"Unexpected default preset: {env['active_preset']}"
    assert get_user_rules_path().exists(), "First-launch protected_rules.yaml was not created"

    # Verify bundled RapidOCR ONNX models actually load and run inference
    parser = svc._get_parser()
    assert parser._release_minus_tpl is not None, "Missing release_minus_badge.png"
    assert parser._grid_lock_tpl is not None, "Missing grid_lock_badge.png"
    assert parser._detail_lock_tpl is not None, "Missing detail_lock_badge.png"
    dummy = np.full((64, 160, 3), 240, dtype=np.uint8)
    parser.ocr.recognize_one(dummy)

    # Verify UI server dispatches index, CSS, JS, pixel icon, and catalog API cleanly
    srv = LocalUIServer(svc, port=0)
    st_idx, _, body_idx, _ = srv.dispatch("GET", "/")
    assert st_idx == 200 and b"__KIBO_TOKEN__" not in body_idx, "UI index dispatch failed"
    st_cat, _, body_cat, _ = srv.dispatch("GET", "/api/catalog")
    assert st_cat == 200 and b"500020" in body_cat, "Catalog API dispatch failed"
    st_ico, _, body_ico, _ = srv.dispatch("GET", "/assets/pixel_icons/tex_icon_pet_500020_1.webp")
    assert st_ico == 200 and len(body_ico) > 50, "Pixel icon serving failed"

    # Verify pywebview module imports cleanly inside frozen bundle
    import webview  # noqa: F401

    if clean_after:
        if not user_rules_existed and get_user_rules_path().exists():
            get_user_rules_path().unlink()
        if not runs_existed and get_runs_dir().exists():
            import shutil

            shutil.rmtree(get_runs_dir(), ignore_errors=True)

    summary = {
        "ok": True,
        "version": APP_VERSION,
        "frozen": is_frozen(),
        "app_dir": str(get_app_dir()),
        "codex_count": env["catalog_codex_count"],
        "active_preset": env["active_preset"],
    }
    if out_file:
        Path(out_file).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if sys.stdout is not None:
        print(f"[SMOKE-TEST OK] {json.dumps(summary, ensure_ascii=False)}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="《蓝色星原：旅谣》奇波自动整理助手（桌面版）")
    parser.add_argument("--browser", action="store_true", help="使用默认浏览器打开界面而非桌面窗口")
    parser.add_argument("--port", type=int, default=0, help="指定本地服务端口（默认随机空闲端口）")
    parser.add_argument("--no-admin", action="store_true", help="跳过自动管理员提权（仅用于离线查看或开发调试）")
    parser.add_argument("--smoke-test", action="store_true", help="运行无界面启动自检并退出（用于打包验证）")
    parser.add_argument("--smoke-test-clean", action="store_true", help="自检后清理临时生成的首次配置文件")
    parser.add_argument("--smoke-test-out", default="", help="将自检结果 JSON 写入指定文件")
    args = parser.parse_args()

    if args.smoke_test:
        # In console=False frozen builds, sys.stdout/stderr are None; bind in-memory
        # buffers so third-party warnings/logging never raise AttributeError or create runs/.
        if sys.stdout is None:
            sys.stdout = io.StringIO()
        if sys.stderr is None:
            sys.stderr = io.StringIO()
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and hasattr(stream, "reconfigure"):
                try:
                    stream.reconfigure(encoding="utf-8", errors="replace")
                except Exception:
                    pass
        try:
            rc = _run_smoke_test(clean_after=args.smoke_test_clean, out_file=args.smoke_test_out)
        except BaseException as exc:
            import json

            err_payload = {
                "ok": False,
                "error": str(exc),
                "traceback": traceback.format_exc(),
                "frozen": is_frozen(),
            }
            if args.smoke_test_out:
                try:
                    Path(args.smoke_test_out).write_text(
                        json.dumps(err_payload, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                except Exception:
                    pass
            try:
                sys.stderr.write(err_payload["traceback"] + "\n")
                sys.stderr.flush()
            except Exception:
                pass
            rc = 1
        sys.exit(rc)

    _ensure_stdio_for_windowed_exe()

    # Always launch elevated on Windows unless explicitly bypassed via --no-admin
    # (frozen EXE already embeds requireAdministrator in its UAC manifest).
    if sys.platform == "win32" and not args.no_admin and not is_running_as_admin():
        if relaunch_as_admin():
            sys.exit(0)
        print("[提示] 未授予管理员权限，程序已退出（如需无提权离线调试可加 --no-admin 参数）。")
        sys.exit(1)

    enable_dpi_awareness()

    window_holder: list = []
    shutdown_event = threading.Event()
    exit_requested = threading.Event()

    def _request_exit() -> None:
        if exit_requested.is_set():
            return
        exit_requested.set()
        shutdown_event.set()
        if window_holder:
            try:
                window_holder[0].destroy()
            except Exception:
                pass

        # Safety net so the old instance never lingers if WebView2 teardown stalls
        def _force_exit() -> None:
            os._exit(0)

        t = threading.Timer(3.0, _force_exit)
        t.daemon = True
        t.start()

    def _on_automation_state(active: bool) -> None:
        if not window_holder:
            return
        win = window_holder[0]
        try:
            if active:
                win.minimize()
            else:
                win.restore()
        except Exception:
            pass

    def _pick_image() -> str:
        # Prefer pywebview native dialog when desktop window is active
        if window_holder:
            try:
                import webview

                res = window_holder[0].create_file_dialog(
                    webview.FileDialog.OPEN,
                    allow_multiple=False,
                    file_types=("图片文件 (*.png;*.jpg;*.jpeg;*.bmp;*.webp)", "所有文件 (*.*)"),
                )
                if res and len(res) > 0:
                    return str(res[0])
                return ""
            except Exception:
                pass
        from src.ui_server import _pick_image_file_dialog

        return _pick_image_file_dialog()

    svc = KiboOrganizerService(on_automation_state=_on_automation_state)
    server = LocalUIServer(
        svc,
        port=args.port,
        file_picker=_pick_image,
        on_request_exit=_request_exit,
    )
    url = server.start()

    use_browser = args.browser
    if not use_browser:
        try:
            import webview
        except ImportError:
            print("[提示] 未安装 pywebview，将自动在默认浏览器打开界面（安装方式：pip install pywebview）。")
            use_browser = True

    if use_browser:
        print(f"奇波自动整理助手 Web 界面已启动: {url}")
        print("按 Ctrl+C 退出程序。")
        webbrowser.open(url)
        try:
            while not shutdown_event.is_set():
                shutdown_event.wait(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            server.stop()
        return

    import webview  # type: ignore

    win = webview.create_window(
        title=f"奇波自动整理助手 v{APP_VERSION} · 《蓝色星原：旅谣》",
        url=url,
        width=1320,
        height=860,
        min_size=(1040, 680),
        background_color="#f4f7fb",
    )
    window_holder.append(win)
    try:
        webview.start(gui="edgechromium")
    except Exception:
        # Graceful fallback if WebView2 runtime is missing on an older machine
        print(f"[提示] WebView2 启动失败，自动切换为浏览器模式: {url}")
        webbrowser.open(url)
        try:
            while not shutdown_event.is_set():
                shutdown_event.wait(0.5)
        except KeyboardInterrupt:
            pass
    finally:
        server.stop()


if __name__ == "__main__":
    main()
