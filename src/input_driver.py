"""Win32 SendInput mouse & keyboard driver with global F12 + corner emergency stop."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import random
import threading
import time

from .capture import WindowRect, enable_dpi_awareness

user32 = ctypes.windll.user32

# Win32 SendInput constants
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_SCANCODE = 0x0008
KEYEVENTF_KEYUP = 0x0002

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

VK_F12 = 0x7B

# Hardware scan codes for box navigation
SCANCODES = {
    "a": 0x1E,
    "d": 0x20,
    "esc": 0x01,
}


class EmergencyStopError(KeyboardInterrupt):
    """Raised when the user presses F12 or moves mouse to top-left corner."""


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wt.DWORD),
        ("union", _INPUT_UNION),
    ]


def check_emergency_stop(corner_failsafe: bool = True) -> None:
    """Abort immediately if F12 is held or cursor is shoved to top-left corner."""
    if user32.GetAsyncKeyState(VK_F12) & 0x8000:
        raise EmergencyStopError("检测到急停热键 [F12]，已立即中止所有操作！")
    if corner_failsafe:
        pt = wt.POINT()
        if user32.GetCursorPos(ctypes.byref(pt)):
            if pt.x <= 4 and pt.y <= 4:
                raise EmergencyStopError("检测到鼠标移至屏幕左上角急停区，已立即中止所有操作！")


def _to_virtual_abs(x: int, y: int) -> tuple[int, int]:
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = max(1, user32.GetSystemMetrics(SM_CXVIRTUALSCREEN) - 1)
    vh = max(1, user32.GetSystemMetrics(SM_CYVIRTUALSCREEN) - 1)
    abs_x = int(round((x - vx) * 65535.0 / vw))
    abs_y = int(round((y - vy) * 65535.0 / vh))
    return max(0, min(65535, abs_x)), max(0, min(65535, abs_y))


def _send_mouse(flags: int, x: int = 0, y: int = 0) -> None:
    extra = ctypes.c_ulong(0)
    inp = INPUT(type=INPUT_MOUSE)
    inp.union.mi = MOUSEINPUT(
        dx=x,
        dy=y,
        mouseData=0,
        dwFlags=flags,
        time=0,
        dwExtraInfo=ctypes.pointer(extra),
    )
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


class InputDriver:
    def __init__(
        self,
        corner_failsafe: bool = True,
        jitter_px: int = 1,
        cancel_event: threading.Event | None = None,
    ) -> None:
        enable_dpi_awareness()
        self.corner_failsafe = corner_failsafe
        self.jitter_px = jitter_px
        self.cancel_event = cancel_event

    def _guard(self) -> None:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise EmergencyStopError("收到取消信号，已立即中止所有操作！")
        check_emergency_stop(self.corner_failsafe)

    def sleep(self, seconds: float) -> None:
        """Emergency-stop-aware sleep."""
        end = time.perf_counter() + seconds
        while True:
            self._guard()
            rem = end - time.perf_counter()
            if rem <= 0:
                break
            time.sleep(min(0.03, rem))

    def move_screen(self, x: int, y: int) -> None:
        self._guard()
        ax, ay = _to_virtual_abs(x, y)
        _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay)

    def click_screen(self, x: int, y: int, hold_sec: float = 0.045, post_delay: float = 0.06) -> None:
        self._guard()
        jx = x + random.randint(-self.jitter_px, self.jitter_px)
        jy = y + random.randint(-self.jitter_px, self.jitter_px)
        ax, ay = _to_virtual_abs(jx, jy)
        _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay)
        self.sleep(0.035)
        _send_mouse(MOUSEEVENTF_LEFTDOWN)
        self.sleep(hold_sec + random.uniform(0.0, 0.015))
        _send_mouse(MOUSEEVENTF_LEFTUP)
        if post_delay > 0:
            self.sleep(post_delay)

    def click_norm(
        self,
        win: WindowRect,
        nx: float,
        ny: float,
        hold_sec: float = 0.045,
        post_delay: float = 0.06,
    ) -> tuple[int, int]:
        sx, sy = win.norm_to_screen(nx, ny)
        self.click_screen(sx, sy, hold_sec=hold_sec, post_delay=post_delay)
        return sx, sy

    def move_norm(self, win: WindowRect, nx: float, ny: float) -> None:
        sx, sy = win.norm_to_screen(nx, ny)
        self.move_screen(sx, sy)

    def press_key(self, key: str, hold_sec: float = 0.05, post_delay: float = 0.12) -> None:
        self._guard()
        sc = SCANCODES[key.lower()]
        extra = ctypes.c_ulong(0)
        down = INPUT(type=INPUT_KEYBOARD)
        down.union.ki = KEYBDINPUT(0, sc, KEYEVENTF_SCANCODE, 0, ctypes.pointer(extra))
        up = INPUT(type=INPUT_KEYBOARD)
        up.union.ki = KEYBDINPUT(0, sc, KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP, 0, ctypes.pointer(extra))
        user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
        self.sleep(hold_sec)
        user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))
        if post_delay > 0:
            self.sleep(post_delay)
