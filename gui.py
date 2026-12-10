#!/usr/bin/env python3
"""Desktop GUI entry point for Azur Promilia Kibo Auto-Organizer.

Launches a native lightweight WebView2 desktop window (via pywebview) backed by
the local 127.0.0.1 HTTP bridge. Automatically minimizes when scanning/selecting
in-game and restores when finished or stopped via F12.

Falls back cleanly to the default system browser if `--browser` is passed or if
pywebview / WebView2 is unavailable.
"""

from __future__ import annotations

import argparse
import sys
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.app_service import KiboOrganizerService
from src.capture import enable_dpi_awareness
from src.paths import APP_VERSION
from src.ui_server import LocalUIServer


def main() -> None:
    parser = argparse.ArgumentParser(description="《蓝色星原：旅谣》奇波自动整理助手（桌面版）")
    parser.add_argument("--browser", action="store_true", help="使用默认浏览器打开界面而非桌面窗口")
    parser.add_argument("--port", type=int, default=0, help="指定本地服务端口（默认随机空闲端口）")
    args = parser.parse_args()

    enable_dpi_awareness()

    window_holder: list = []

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
    server = LocalUIServer(svc, port=args.port, file_picker=_pick_image)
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
            while True:
                time.sleep(0.5)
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
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    finally:
        server.stop()


if __name__ == "__main__":
    main()
