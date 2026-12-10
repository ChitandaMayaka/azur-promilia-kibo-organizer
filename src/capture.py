"""Windows game window locator and fast MSS screen capture with DPI awareness."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
from dataclasses import dataclass
from typing import Callable

import cv2
import mss
import numpy as np


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
shell32 = ctypes.windll.shell32

DEFAULT_WINDOW_KEYWORDS = ("蓝色星原", "AzurPromilia", "Azur Promilia")


def enable_dpi_awareness() -> None:
    """Make Win32 rect APIs and MSS use identical physical screen pixels."""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def is_running_as_admin() -> bool:
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


@dataclass
class WindowRect:
    hwnd: int
    title: str
    left: int
    top: int
    width: int
    height: int

    @property
    def aspect_ratio(self) -> float:
        return self.width / max(self.height, 1)

    def norm_to_screen(self, nx: float, ny: float) -> tuple[int, int]:
        return (
            self.left + int(round(nx * self.width)),
            self.top + int(round(ny * self.height)),
        )


def _get_window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


def _get_client_rect_screen(hwnd: int) -> tuple[int, int, int, int] | None:
    rect = wt.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    if w < 320 or h < 180:
        return None
    pt = wt.POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        return None
    return pt.x, pt.y, w, h


def find_game_window(
    title_keywords: tuple[str, ...] | list[str] = DEFAULT_WINDOW_KEYWORDS,
) -> WindowRect:
    """Locate the visible Azur Promilia game window and return its client area."""
    enable_dpi_awareness()
    candidates: list[WindowRect] = []
    kws = [k.lower() for k in title_keywords if k]

    WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        title = _get_window_title(hwnd)
        if not title:
            return True
        tlow = title.lower()
        if any(kw in tlow for kw in kws):
            cr = _get_client_rect_screen(hwnd)
            if cr is not None:
                left, top, w, h = cr
                candidates.append(WindowRect(hwnd=hwnd, title=title, left=left, top=top, width=w, height=h))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    if not candidates:
        raise RuntimeError(
            f"未找到游戏窗口（匹配关键字: {list(title_keywords)}）。"
            "请确认《蓝色星原：旅谣》已启动且未最小化，或使用 --window-title 指定窗口标题。"
        )
    # Pick the largest matching window (ignores tiny launcher/helper windows)
    candidates.sort(key=lambda r: r.width * r.height, reverse=True)
    return candidates[0]


def focus_window(hwnd: int) -> None:
    """Restore (if minimized) and bring window to foreground."""
    SW_RESTORE = 9
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.25)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.2)


def refresh_window_rect(win: WindowRect) -> WindowRect:
    cr = _get_client_rect_screen(win.hwnd)
    if cr is None:
        raise RuntimeError("游戏窗口已关闭或最小化，无法获取客户区坐标。")
    left, top, w, h = cr
    return WindowRect(hwnd=win.hwnd, title=win.title, left=left, top=top, width=w, height=h)


class ScreenCapturer:
    """Fast BGR frame grabber scoped to the game window's client rect."""

    def __init__(self, win: WindowRect) -> None:
        enable_dpi_awareness()
        self.win = win
        self._sct = mss.mss()

    def close(self) -> None:
        try:
            self._sct.close()
        except Exception:
            pass

    def __enter__(self) -> "ScreenCapturer":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def grab(self) -> np.ndarray:
        """Grab current game client area as a BGR numpy array."""
        self.win = refresh_window_rect(self.win)
        mon = {
            "left": self.win.left,
            "top": self.win.top,
            "width": self.win.width,
            "height": self.win.height,
        }
        raw = np.asarray(self._sct.grab(mon), dtype=np.uint8)
        return cv2.cvtColor(raw, cv2.COLOR_BGRA2BGR)

    @staticmethod
    def frame_diff(a: np.ndarray, b: np.ndarray) -> float:
        if a.shape != b.shape:
            return 255.0
        return float(np.abs(a.astype(np.float32) - b.astype(np.float32)).mean())

    def wait_stable(
        self,
        timeout: float = 0.75,
        poll: float = 0.05,
        threshold: float = 1.8,
        roi_fn: Callable[[np.ndarray], np.ndarray] | None = None,
    ) -> np.ndarray:
        """Wait until two consecutive frames settle below diff threshold."""
        deadline = time.perf_counter() + timeout
        prev = self.grab()
        prev_r = roi_fn(prev) if roi_fn else prev
        while time.perf_counter() < deadline:
            time.sleep(poll)
            cur = self.grab()
            cur_r = roi_fn(cur) if roi_fn else cur
            if self.frame_diff(prev_r, cur_r) <= threshold:
                return cur
            prev, prev_r = cur, cur_r
        return prev

    def wait_changed_then_stable(
        self,
        before_roi: np.ndarray,
        roi_fn: Callable[[np.ndarray], np.ndarray],
        change_timeout: float = 0.70,
        min_change: float = 3.5,
        stable_timeout: float = 0.45,
        stable_threshold: float = 1.8,
        poll: float = 0.04,
    ) -> tuple[np.ndarray, bool]:
        """Wait for ROI to change from `before_roi`, then settle."""
        deadline = time.perf_counter() + change_timeout
        changed = False
        cur = self.grab()
        while time.perf_counter() < deadline:
            cur = self.grab()
            if self.frame_diff(before_roi, roi_fn(cur)) >= min_change:
                changed = True
                break
            time.sleep(poll)
        settled = self.wait_stable(
            timeout=stable_timeout,
            poll=poll,
            threshold=stable_threshold,
            roi_fn=roi_fn,
        )
        return settled, changed
