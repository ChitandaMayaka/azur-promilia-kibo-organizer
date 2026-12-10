"""Visual parser for 奇波小屋 (Kibo Box) screenshots and live frames.

Handles:
  - UI mode detection (normal vs release mode vs unknown)
  - Box number & label OCR ("01 金冠", "03 铜冠", "06 土")
  - 5x6 grid slot state detection (occupied, locked, deployed/working, release-selected)
  - Right detail panel parsing (total score, level, lock, 6-dim radar grades, signature skill)
  - 4-layer Fail-Safe rare variant detection (异色 / 星彩 / 闪光 / 未知徽章)
  - Perceptual hash fingerprinting for execution-time double-check
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import yaml

from ..models import (
    GRADE_ORDER,
    KiboRecord,
    STAT_DIMS,
    StatValue,
    grade_to_int,
)
from ..paths import get_templates_dir, get_ui_layout_path
from .ocr_engine import OCREngine
from .species_matcher import SpeciesMatcher

DEFAULT_LAYOUT_PATH = get_ui_layout_path()
DEFAULT_TEMPLATES_DIR = get_templates_dir()


def imread_unicode(path: Path | str, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    """Read an image safely from Windows paths containing non-ASCII characters."""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None
    if not raw:
        return None
    arr = np.frombuffer(raw, dtype=np.uint8)
    return cv2.imdecode(arr, flags)


def imwrite_unicode(path: Path | str, img: np.ndarray) -> bool:
    """Write an image safely to Windows paths containing non-ASCII characters."""
    fp = Path(path)
    ext = fp.suffix or ".png"
    ok, buf = cv2.imencode(ext, img)
    if not ok:
        return False
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_bytes(buf.tobytes())
    return True

# Regex for radar vertex OCR like "A2,450", "S41.5%", "C 5,404", "SSS 300", "B16.3%"
_RADAR_FULL_RE = re.compile(r"^\s*(SSS|SS|[SABCDEF])\s*[\.\,:;：]?\s*([\d,\.]+%?)", re.IGNORECASE)
# Fallback when bright radar line / flame occludes the white number, leaving e.g. "D", "A", "C%("
_RADAR_GRADE_ONLY_RE = re.compile(r"^\s*(SSS|SS|[SABCDEF])(?:\s*[^\w\u4e00-\u9fff]{0,4})\s*$", re.IGNORECASE)
_DIGITS_RE = re.compile(r"(\d+)")
_BOX_NUM_RE = re.compile(r"(\d{1,2})")


def load_layout(path: Path | None = None) -> dict[str, Any]:
    target = path or get_ui_layout_path()
    with open(target, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def compute_phash(img: np.ndarray) -> str:
    """Compute a 64-bit DCT perceptual hash as a 16-char hex string."""
    if img is None or img.size == 0:
        return "0" * 16
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    dct = cv2.dct(small)
    low = dct[:8, :8].flatten()
    med = float(np.median(low[1:]))  # exclude DC term
    bits = "".join("1" if v > med else "0" for v in low)
    return f"{int(bits, 2):016x}"


def phash_distance(h1: str, h2: str) -> int:
    if not h1 or not h2:
        return 64
    return (int(h1, 16) ^ int(h2, 16)).bit_count()


class KiboBoxParser:
    def __init__(
        self,
        catalog: dict[str, Any],
        layout: dict[str, Any] | None = None,
        templates_dir: Path | None = None,
        ocr: OCREngine | None = None,
    ) -> None:
        self.layout = layout or load_layout()
        self.ocr = ocr or OCREngine.get()
        self.species_matcher = SpeciesMatcher(catalog)
        self.ref_w = int(self.layout["reference_resolution"]["width"])
        self.ref_h = int(self.layout["reference_resolution"]["height"])
        self.th = self.layout["thresholds"]
        self.templates_dir = templates_dir or get_templates_dir()
        self._badge_templates: dict[str, np.ndarray] = {}
        self._release_minus_tpl: np.ndarray | None = None
        self._grid_lock_tpl: np.ndarray | None = None
        self._detail_lock_tpl: np.ndarray | None = None
        self._load_templates()

    def _load_templates(self) -> None:
        for key, fn in (
            ("shiny", "badge_shiny.png"),
            ("starcolor", "badge_starcolor.png"),
            ("flash", "badge_flash.png"),
        ):
            fp = self.templates_dir / fn
            if fp.exists():
                im = imread_unicode(fp)
                if im is not None:
                    self._badge_templates[key] = im
        for attr, fn in (
            ("_release_minus_tpl", "release_minus_badge.png"),
            ("_grid_lock_tpl", "grid_lock_badge.png"),
            ("_detail_lock_tpl", "detail_lock_badge.png"),
        ):
            fp = self.templates_dir / fn
            if fp.exists():
                im = imread_unicode(fp)
                if im is not None:
                    setattr(self, attr, im)

    # ---- Geometry helpers ----

    @staticmethod
    def crop_norm(frame: np.ndarray, box: list[float] | tuple[float, float, float, float]) -> np.ndarray:
        h, w = frame.shape[:2]
        x1 = max(0, min(w - 1, int(round(box[0] * w))))
        y1 = max(0, min(h - 1, int(round(box[1] * h))))
        x2 = max(x1 + 1, min(w, int(round(box[2] * w))))
        y2 = max(y1 + 1, min(h, int(round(box[3] * h))))
        return frame[y1:y2, x1:x2]

    def norm_to_px(self, frame_shape: tuple[int, ...], pt: list[float] | tuple[float, float]) -> tuple[int, int]:
        h, w = frame_shape[:2]
        return int(round(pt[0] * w)), int(round(pt[1] * h))

    def slot_click_norm(self, row: int, col: int) -> tuple[float, float]:
        g = self.layout["grid"]
        cx = g["col_centers_x"][col]
        cy = g["row_pill_y"][row] + g["click_offset_y"]
        return cx, cy

    def _slot_rel_box(self, row: int, col: int, rel_key: str) -> tuple[float, float, float, float]:
        g = self.layout["grid"]
        cx = g["col_centers_x"][col]
        py = g["row_pill_y"][row]
        dx1, dy1, dx2, dy2 = g[rel_key]
        return (cx + dx1, py + dy1, cx + dx2, py + dy2)

    # ---- Page & mode detection ----

    def detect_ui_mode(self, frame: np.ndarray) -> str:
        """Return 'normal', 'release', or 'unknown'."""
        pr = self.layout["page_regions"]
        # Check yellow "确认放生" button (unique to release mode)
        confirm_crop = self.crop_norm(frame, pr["confirm_release_btn"])
        hsv_c = cv2.cvtColor(confirm_crop, cv2.COLOR_BGR2HSV)
        yellow_ratio = float(
            ((hsv_c[:, :, 0] >= 16) & (hsv_c[:, :, 0] <= 34) & (hsv_c[:, :, 1] > 75) & (hsv_c[:, :, 2] > 180)).mean()
        )
        if yellow_ratio >= 0.45:
            return "release"

        # Check dark "喂食" button (unique to normal mode)
        feed_crop = self.crop_norm(frame, pr["feed_button"])
        hsv_f = cv2.cvtColor(feed_crop, cv2.COLOR_BGR2HSV)
        dark_ratio = float((hsv_f[:, :, 2] < 80).mean())
        if dark_ratio >= 0.45:
            return "normal"

        # Fallback: OCR header title "奇波小屋"
        title_txt, _ = self.ocr.recognize_one(self.crop_norm(frame, pr["header_title"]))
        if "奇波" in title_txt or "小屋" in title_txt:
            sel_txt, _ = self.ocr.recognize_one(self.crop_norm(frame, pr["selected_count_box"]))
            if "已选" in sel_txt:
                return "release"
            return "normal"
        return "unknown"

    def parse_box_header(self, frame: np.ndarray) -> tuple[str, str]:
        """Parse bottom-left box number and label (e.g. ('01', '01 金冠'))."""
        crop = self.crop_norm(frame, self.layout["page_regions"]["box_title"])
        raw, _ = self.ocr.recognize_one(crop)
        # Strip trailing edit-pencil artifacts like 区 / 口
        cleaned = raw.strip().rstrip("区口乙公么[]")
        m = _BOX_NUM_RE.search(cleaned)
        if m:
            num = m.group(1).zfill(2)
            # Clean up minor OCR noise on 01/03/06
            rest = cleaned[m.end():].strip()
            # If rest is a single punctuation symbol like '+' (from '土' at low res), keep clean
            label = f"{num} {rest}".strip() if rest else num
            return num, label
        return "", cleaned

    def parse_release_selected_count(
        self, frame: np.ndarray, expected: int | None = None
    ) -> int | None:
        """Parse '已选：4', '已选：0', or 3-digit '已选：111' in release mode.

        When `expected` is supplied and the raw OCR jumps implausibly (e.g. '111'
        misread as '11'), falls back to a crisp binarized dark-on-white numeric pass.
        """
        crop = self.crop_norm(frame, self.layout["page_regions"]["selected_count_box"])
        raw, _ = self.ocr.recognize_one(crop)
        m = _DIGITS_RE.search(raw)
        val1 = int(m.group(1)) if m else None
        if val1 is not None and (expected is None or abs(val1 - expected) <= 1):
            return val1

        # Fallback 1: right numeric half (handles tiny single-digit '0' or 3-digit '111')
        num_crop = crop[:, int(crop.shape[1] * 0.58) :]
        raw2, _ = self.ocr.recognize_one(num_crop)
        m2 = _DIGITS_RE.search(raw2)
        val2 = int(m2.group(1)) if m2 else None
        if val2 is not None and (expected is None or abs(val2 - expected) <= 1):
            return val2

        # Fallback 2: high-contrast dark-text-on-white padded crop (prevents '111' -> '11' CTC collapse on yellow bg)
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        # Yellow pill background has high luminance (~210+); brown-black digits are < 145
        bw = np.where(gray < 145, 0, 255).astype(np.uint8)
        bw_bgr = cv2.cvtColor(
            cv2.copyMakeBorder(bw, 8, 8, 12, 12, cv2.BORDER_CONSTANT, value=255),
            cv2.COLOR_GRAY2BGR,
        )
        raw3, _ = self.ocr.recognize_one(bw_bgr)
        m3 = _DIGITS_RE.search(raw3)
        val3 = int(m3.group(1)) if m3 else None
        if val3 is not None and (expected is None or abs(val3 - expected) <= 1):
            return val3

        # Return best available parsed integer even if outside expected window
        for v in (val1, val3, val2):
            if v is not None:
                return v
        return None

    # ---- Grid slot detectors ----

    def is_slot_occupied(self, frame: np.ndarray, row: int, col: int) -> bool:
        pill = self.crop_norm(frame, self._slot_rel_box(row, col, "pill_box_rel"))
        gray = cv2.cvtColor(pill, cv2.COLOR_BGR2GRAY)
        dark_ratio = float((gray < 120).mean())
        return dark_ratio >= self.th["slot_occupied_dark_ratio"]

    def is_slot_deployed(self, frame: np.ndarray, row: int, col: int) -> bool:
        """Detect top-right character/work speech bubble (出战 / 编队 / 打工中).

        Must be called on a CLEAN page frame (before clicking slot) so the bright
        white-cyan selection spotlight does not trigger false positives!
        """
        patch = self.crop_norm(frame, self._slot_rel_box(row, col, "deployed_rel"))
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        # Reject red 'NEW' tag or red '!' dot
        red_ratio = float(
            (((hsv[:, :, 0] <= 12) | (hsv[:, :, 0] >= 165)) & (hsv[:, :, 1] > 80) & (hsv[:, :, 2] > 130)).mean()
        )
        if red_ratio >= float(self.th.get("deployed_max_red_ratio", 0.05)):
            return False
        pure_white = float(((hsv[:, :, 2] > 238) & (hsv[:, :, 1] < 30)).mean())
        dark_ratio = float((hsv[:, :, 2] < 95).mean())
        min_pw = float(self.th.get("deployed_pure_white_ratio", 0.075))
        min_dk = float(self.th.get("deployed_dark_ratio", 0.065))
        return pure_white >= min_pw and dark_ratio >= min_dk

    def detect_release_status_banner(self, frame: np.ndarray, row: int, col: int) -> str:
        """Detect bottom white status pill ('家园中' / '出战中' / etc.) in Release Mode.

        Returns exact status text (e.g. '家园中', '出战中') if slot is blocked, or '' if selectable.
        """
        banner = self.crop_norm(frame, self._slot_rel_box(row, col, "release_banner_rel"))
        bhsv = cv2.cvtColor(banner, cv2.COLOR_BGR2HSV)
        b_white = float(((bhsv[:, :, 2] > 218) & (bhsv[:, :, 1] < 48)).mean())
        b_dark = float((bhsv[:, :, 2] < 120).mean())

        min_w = float(self.th.get("release_banner_white_ratio", 0.36))
        max_d = float(self.th.get("release_banner_max_dark", 0.18))
        if b_white < min_w or b_dark > max_d:
            return ""

        # Verify shifted-up dark score pill exists right above the white banner (rules out empty slots!)
        up_pill = self.crop_norm(frame, self._slot_rel_box(row, col, "release_shifted_pill_rel"))
        up_dark = float((cv2.cvtColor(up_pill, cv2.COLOR_BGR2GRAY) < 120).mean())
        if up_dark < float(self.th.get("release_shifted_pill_dark", 0.25)):
            return ""

        # OCR the white banner text (crop right 78% to skip small leading工种/家园 icon)
        text_crop = banner[:, int(banner.shape[1] * 0.20) :]
        raw, _ = self.ocr.recognize_one(text_crop)
        # Check more specific labels (骑乘/出战/特殊) before single-char 家 (leading horse icon can read as 家)
        for kws, label in (
            (("骑乘", "骑"), "骑乘中"),
            (("出战", "战中"), "出战中"),
            (("特殊", "特", "殊"), "特殊奇波"),
            (("家园", "园中", "家"), "家园中"),
            (("编队", "编"), "编队中"),
            (("对决",), "对决编队中"),
            (("派遣",), "派遣中"),
            (("展示",), "展示中"),
        ):
            if any(kw in raw for kw in kws):
                return label
        cleaned = re.sub(r"[^\u4e00-\u9fff]", "", raw)
        return cleaned if len(cleaned) >= 2 else "家园/出战中"

    def parse_slot_pill_score(self, frame: np.ndarray, row: int, col: int) -> int | None:
        """Read the total_score integer directly from the grid slot's bottom score pill.

        Used to cross-verify that the right detail panel actually updated to the clicked slot!
        """
        pill = self.crop_norm(frame, self._slot_rel_box(row, col, "pill_box_rel"))
        # Right 72% of pill holds the numeric score (left 28% is the circular grade icon)
        w = pill.shape[1]
        num_crop = pill[:, int(w * 0.28) :]
        raw, conf = self.ocr.recognize_one(num_crop)
        m = _DIGITS_RE.search(raw.replace(",", "").replace(" ", ""))
        if m and conf >= 0.55:
            val = int(m.group(1))
            if 500 <= val <= 99999:
                return val
        return None

    def is_slot_locked_grid(self, frame: np.ndarray, row: int, col: int) -> bool:
        """Detect white-circle golden padlock at bottom-right corner of pedestal.

        Uses BGR template matching (scaled from crisp 4K reference template) plus
        saturated gold + pure-white circle verification so gold/wood pedestals and
        yellow/orange Kibo sprites never cause false positives.
        """
        patch = self.crop_norm(frame, self._slot_rel_box(row, col, "slot_lock_rel"))
        if patch.size == 0:
            return False

        min_gold = float(self.th.get("grid_lock_gold_ratio", 0.07))
        min_white = float(self.th.get("grid_lock_white_ratio", 0.22))

        if self._grid_lock_tpl is not None:
            # grid_lock_badge.png was extracted at 3840x2160 reference scale
            tw = max(8, int(round(self._grid_lock_tpl.shape[1] * (frame.shape[1] / 3840.0))))
            th_px = max(8, int(round(self._grid_lock_tpl.shape[0] * (frame.shape[0] / 2160.0))))
            if patch.shape[0] >= th_px and patch.shape[1] >= tw:
                interp = cv2.INTER_AREA if tw < self._grid_lock_tpl.shape[1] else cv2.INTER_CUBIC
                tpl_s = cv2.resize(self._grid_lock_tpl, (tw, th_px), interpolation=interp)
                res = cv2.matchTemplate(patch, tpl_s, cv2.TM_CCOEFF_NORMED)
                _, max_val, _, (mx, my) = cv2.minMaxLoc(res)
                min_sc = float(self.th.get("grid_lock_tpl_score", 0.62))
                if (not np.isfinite(max_val)) or float(max_val) < min_sc:
                    return False
                sub = patch[my : my + th_px, mx : mx + tw]
                hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
                gold_sat = float(
                    ((hsv[:, :, 0] >= 14) & (hsv[:, :, 0] <= 30) & (hsv[:, :, 1] >= 100) & (hsv[:, :, 2] >= 200)).mean()
                )
                white_bg = float(((hsv[:, :, 2] >= 235) & (hsv[:, :, 1] <= 45)).mean())
                return gold_sat >= min_gold and white_bg >= min_white

        # Strict fallback if template file is unavailable
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        gold_sat = float(
            ((hsv[:, :, 0] >= 14) & (hsv[:, :, 0] <= 30) & (hsv[:, :, 1] >= 100) & (hsv[:, :, 2] >= 200)).mean()
        )
        white_bg = float(((hsv[:, :, 2] >= 235) & (hsv[:, :, 1] <= 45)).mean())
        return gold_sat >= min_gold and white_bg >= min_white

    def is_slot_release_selected(self, frame: np.ndarray, row: int, col: int) -> bool:
        """Detect top-left circular white (-) badge in release mode.

        Uses multi-scale grayscale template matching against the exact (-) circle
        combined with pure-white ring and centered dark '-' bar verification so
        bright sky/background glow or dark pixel sprites never cause false positives.
        """
        win = self.crop_norm(frame, self._slot_rel_box(row, col, "selected_minus_rel"))
        if win.size == 0:
            return False

        min_white = float(self.th.get("release_selected_white", 0.40))
        min_cdark = float(self.th.get("release_selected_center_dark", 0.14))

        if self._release_minus_tpl is not None:
            sx = frame.shape[1] / float(self.ref_w)
            sy = frame.shape[0] / float(self.ref_h)
            tw = max(8, int(round(self._release_minus_tpl.shape[1] * sx)))
            th_px = max(8, int(round(self._release_minus_tpl.shape[0] * sy)))
            if win.shape[0] >= th_px and win.shape[1] >= tw:
                interp = cv2.INTER_CUBIC if sx > 1.0 else cv2.INTER_AREA
                tpl_s = cv2.resize(self._release_minus_tpl, (tw, th_px), interpolation=interp)
                win_g = cv2.cvtColor(win, cv2.COLOR_BGR2GRAY)
                tpl_g = cv2.cvtColor(tpl_s, cv2.COLOR_BGR2GRAY)
                res = cv2.matchTemplate(win_g, tpl_g, cv2.TM_CCOEFF_NORMED)
                _, max_val, _, (mx, my) = cv2.minMaxLoc(res)
                min_sc = float(self.th.get("release_selected_tpl_score", 0.72))
                if (not np.isfinite(max_val)) or float(max_val) < min_sc:
                    return False
                sub = win[my : my + th_px, mx : mx + tw]
                shsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
                pure_white = float(((shsv[:, :, 2] >= 240) & (shsv[:, :, 1] <= 35)).mean())
                cy1, cy2 = int(th_px * 0.35), max(int(th_px * 0.35) + 1, int(th_px * 0.65))
                cx1, cx2 = int(tw * 0.20), max(int(tw * 0.20) + 1, int(tw * 0.80))
                center_dark = float((shsv[cy1:cy2, cx1:cx2, 2] < 95).mean())
                return pure_white >= min_white and center_dark >= min_cdark

        # Strict fallback if template file is unavailable
        hsv = cv2.cvtColor(win, cv2.COLOR_BGR2HSV)
        pure_white = float(((hsv[:, :, 2] >= 240) & (hsv[:, :, 1] <= 35)).mean())
        h, w = win.shape[:2]
        center_dark = float((hsv[int(h * 0.35) : int(h * 0.65), int(w * 0.25) : int(w * 0.75), 2] < 95).mean())
        return pure_white >= min_white and center_dark >= min_cdark

    def get_slot_sprite_crop(self, frame: np.ndarray, row: int, col: int) -> np.ndarray:
        return self.crop_norm(frame, self._slot_rel_box(row, col, "sprite_box_rel")).copy()

    def get_slot_phash(self, frame: np.ndarray, row: int, col: int) -> str:
        return compute_phash(self.get_slot_sprite_crop(frame, row, col))

    # ---- Right detail panel detectors ----

    def is_battle_tab_active(self, frame: np.ndarray) -> bool:
        """Check whether the '战斗信息' tab (showing signature skill) is active (white bg)."""
        patch = self.crop_norm(frame, self.layout["detail_panel"]["battle_tab_box"])
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        return float((hsv[:, :, 2] > 215).mean()) >= 0.45

    def battle_tab_center_norm(self) -> tuple[float, float]:
        b = self.layout["detail_panel"]["battle_tab_box"]
        return ((b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0)

    def is_detail_locked(self, frame: np.ndarray) -> bool:
        """Detect right-panel lock circle button (white+gold=locked, dark-gray=unlocked).

        Uses BGR template matching + center gold + pure-white button face check so
        bright orange/yellow 3D Kibo effects behind the lock button never false-trigger.
        """
        patch = self.crop_norm(frame, self.layout["detail_panel"]["lock_button_box"])
        if patch.size == 0:
            return False

        min_gold = float(self.th.get("lock_gold_ratio", 0.12))
        min_white = float(self.th.get("lock_bright_ratio", 0.18))

        if self._detail_lock_tpl is not None:
            sx = frame.shape[1] / float(self.ref_w)
            sy = frame.shape[0] / float(self.ref_h)
            tw = max(8, int(round(self._detail_lock_tpl.shape[1] * sx)))
            th_px = max(8, int(round(self._detail_lock_tpl.shape[0] * sy)))
            if patch.shape[0] >= th_px and patch.shape[1] >= tw:
                interp = cv2.INTER_CUBIC if sx > 1.0 else cv2.INTER_AREA
                tpl_s = cv2.resize(self._detail_lock_tpl, (tw, th_px), interpolation=interp)
                res = cv2.matchTemplate(patch, tpl_s, cv2.TM_CCOEFF_NORMED)
                _, max_val, _, (mx, my) = cv2.minMaxLoc(res)
                min_sc = float(self.th.get("lock_tpl_score", 0.65))
                if (not np.isfinite(max_val)) or float(max_val) < min_sc:
                    return False
                sub = patch[my : my + th_px, mx : mx + tw]
                hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
                cy1, cy2 = int(th_px * 0.20), max(int(th_px * 0.20) + 1, int(th_px * 0.80))
                cx1, cx2 = int(tw * 0.20), max(int(tw * 0.20) + 1, int(tw * 0.80))
                c_hsv = hsv[cy1:cy2, cx1:cx2]
                gold_c = float(
                    ((c_hsv[:, :, 0] >= 12) & (c_hsv[:, :, 0] <= 34) & (c_hsv[:, :, 1] >= 75) & (c_hsv[:, :, 2] >= 165)).mean()
                )
                white_face = float(((hsv[:, :, 2] >= 235) & (hsv[:, :, 1] <= 45)).mean())
                return gold_c >= min_gold and white_face >= min_white

        # Strict fallback if template file is unavailable
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        h, w = patch.shape[:2]
        c_hsv = hsv[int(h * 0.20) : int(h * 0.80), int(w * 0.20) : int(w * 0.80)]
        gold_c = float(
            ((c_hsv[:, :, 0] >= 12) & (c_hsv[:, :, 0] <= 34) & (c_hsv[:, :, 1] >= 75) & (c_hsv[:, :, 2] >= 165)).mean()
        )
        white_face = float(((hsv[:, :, 2] >= 235) & (hsv[:, :, 1] <= 45)).mean())
        return gold_c >= min_gold and white_face >= min_white

    def detect_rare_badges(self, frame: np.ndarray) -> tuple[bool, bool, bool, bool, list[str]]:
        """4-layer visual rare check on the right detail panel.

        Returns (is_shiny, is_starcolor, is_flash, has_unknown_rare_badge, signals).
        """
        dp = self.layout["detail_panel"]
        strip = self.crop_norm(frame, dp["rare_badge_strip"])
        first_slot = self.crop_norm(frame, dp["rare_badge_first"])

        signals: list[str] = []
        is_shiny = False
        is_starcolor = False
        is_flash = False
        has_unknown = False

        # 1) Universal presence check across badge strip (split into up to 3 badge windows)
        hsv_s = cv2.cvtColor(strip, cv2.COLOR_BGR2HSV)
        gray_s = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
        sh, sw = strip.shape[:2]
        # Check sliding windows (first slot + any second/third badge to the right)
        any_badge_present = False
        for win in (first_slot, strip[:, : max(1, sw // 2)], strip[:, max(0, sw // 3) :]):
            if win.size == 0:
                continue
            whsv = cv2.cvtColor(win, cv2.COLOR_BGR2HSV)
            wgray = cv2.cvtColor(win, cv2.COLOR_BGR2GRAY)
            sat_r = float((whsv[:, :, 1] > 45).mean())
            edge_m = float(cv2.Canny(wgray, 50, 150).mean())
            if sat_r >= self.th["rare_badge_sat_ratio"] and edge_m >= self.th["rare_badge_edge_mean"]:
                any_badge_present = True
                break

        # 2) Template matching against official 异色 / 星彩 / 闪光 badge icons (scaled to current frame)
        scale_x = frame.shape[1] / float(self.ref_w)
        scale_y = frame.shape[0] / float(self.ref_h)
        tpl_scores: dict[str, float] = {}
        for key, tpl in self._badge_templates.items():
            tw = max(8, int(round(tpl.shape[1] * scale_x)))
            th_px = max(8, int(round(tpl.shape[0] * scale_y)))
            if tw > strip.shape[1] or th_px > strip.shape[0]:
                continue
            resized = cv2.resize(tpl, (tw, th_px), interpolation=cv2.INTER_AREA)
            res = cv2.matchTemplate(strip, resized, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, _ = cv2.minMaxLoc(res)
            if np.isfinite(max_val):
                tpl_scores[key] = float(max_val)

        # Notice: multiple badges can match simultaneously (e.g. 异色+闪光)!
        if tpl_scores.get("shiny", 0.0) >= 0.72:
            is_shiny = True
            signals.append(f"异色徽章({tpl_scores['shiny']:.2f})")
        if tpl_scores.get("starcolor", 0.0) >= 0.72:
            is_starcolor = True
            signals.append(f"星彩徽章({tpl_scores['starcolor']:.2f})")
        if tpl_scores.get("flash", 0.0) >= 0.72:
            is_flash = True
            signals.append(f"闪光徽章({tpl_scores['flash']:.2f})")

        # Fail-Safe: badge pixels clearly present, even if none of the 3 templates exceeded 0.72
        if any_badge_present and not (is_shiny or is_starcolor or is_flash):
            # Pick best-matching template if moderately close, else mark unknown rare badge
            best_k = max(tpl_scores, key=tpl_scores.get) if tpl_scores else ""
            best_v = tpl_scores.get(best_k, 0.0)
            if best_v >= 0.55:
                if best_k == "shiny":
                    is_shiny = True
                    signals.append(f"异色徽章({best_v:.2f})")
                elif best_k == "starcolor":
                    is_starcolor = True
                    signals.append(f"星彩徽章({best_v:.2f})")
                elif best_k == "flash":
                    is_flash = True
                    signals.append(f"闪光徽章({best_v:.2f})")
            else:
                has_unknown = True
                signals.append("未知稀有徽章(保底保护)")

        # 3) Backup flash detection: iridescent pure-white shiny DNA bar with dark charcoal text
        # (Normal blue/purple/gold/gray DNA bars have WHITE text; empty slots have NO dark text!)
        min_pw = float(self.th.get("shiny_dna_bright_ratio", 0.40))
        min_dk = float(self.th.get("shiny_dna_dark_text_ratio", 0.002))
        for idx, dna_box in enumerate(dp["dna_slots"], 1):
            dcrop = self.crop_norm(frame, dna_box)
            dhsv = cv2.cvtColor(dcrop, cv2.COLOR_BGR2HSV)
            pw = float(((dhsv[:, :, 2] > 238) & (dhsv[:, :, 1] < 45)).mean())
            right_hsv = dhsv[:, int(dcrop.shape[1] * 0.25) :]
            dark_txt = float((right_hsv[:, :, 2] < 130).mean())
            if pw >= min_pw and dark_txt >= min_dk:
                is_flash = True
                signals.append(f"闪光因子槽{idx}(白度{pw:.2f})")

        return is_shiny, is_starcolor, is_flash, has_unknown, signals

    @staticmethod
    def _enhance_radar_crop(patch: np.ndarray) -> np.ndarray:
        """Boost local contrast on washed-out radar labels (e.g. white lines behind digits)."""
        lab = cv2.cvtColor(patch, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=2.8, tileGridSize=(4, 4))
        l_eq = clahe.apply(l_ch)
        merged = cv2.cvtColor(cv2.merge([l_eq, a_ch, b_ch]), cv2.COLOR_LAB2BGR)
        # Gentle unsharp mask
        blur = cv2.GaussianBlur(merged, (0, 0), 1.0)
        return cv2.addWeighted(merged, 1.45, blur, -0.45, 0)

    @staticmethod
    def _extract_grade_from_text(ocr_text: str) -> tuple[str, str, bool]:
        """Return (grade, raw_value, had_digits)."""
        txt = (ocr_text or "").strip().upper()
        m = _RADAR_FULL_RE.match(txt)
        if m:
            return m.group(1).upper(), m.group(2), True
        m2 = _RADAR_GRADE_ONLY_RE.match(txt)
        if m2:
            return m2.group(1).upper(), "", False
        return "", "", False

    @staticmethod
    def _gold_glyph_fallback(patch: np.ndarray, ocr_text: str) -> str:
        """Detect stylized golden S/SS/SSS ONLY when OCR missed the leading grade letter.

        Uses connected-component filtering to ignore stray fire/flame particles.
        """
        h, w = patch.shape[:2]
        # Focus strictly on left 52% text band (y: 12%..88%)
        band = patch[int(h * 0.12) : max(1, int(h * 0.88)), : max(1, int(w * 0.52))]
        if band.size == 0:
            return ""
        hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
        gold_mask = (
            (hsv[:, :, 0] >= 10)
            & (hsv[:, :, 0] <= 32)
            & (hsv[:, :, 1] > 105)
            & (hsv[:, :, 2] > 145)
        ).astype(np.uint8)
        n_labels, _, stats_cc, _ = cv2.connectedComponentsWithStats(gold_mask, connectivity=8)
        min_area = max(6, int(band.shape[0] * band.shape[1] * 0.035))
        glyph_blobs = []
        for lbl in range(1, n_labels):
            area = int(stats_cc[lbl, cv2.CC_STAT_AREA])
            bw = int(stats_cc[lbl, cv2.CC_STAT_WIDTH])
            bh = int(stats_cc[lbl, cv2.CC_STAT_HEIGHT])
            if area >= min_area and bh >= band.shape[0] * 0.35:
                glyph_blobs.append((bw, bh, area))
        if not glyph_blobs:
            return ""
        txt = (ocr_text or "").strip().upper()
        if txt.startswith("555"):
            return "SSS"
        if txt.startswith("55"):
            return "SS"
        # Count distinct S-sized vertical blobs (1 blob -> S, 2 -> SS, 3 -> SSS)
        if len(glyph_blobs) >= 3:
            return "SSS"
        if len(glyph_blobs) == 2:
            return "SS"
        return "S"

    def _parse_radar_stat(
        self, frame: np.ndarray, dim: str, ocr_text: str, ocr_conf: float
    ) -> StatValue:
        """Parse one radar vertex [Grade] [Value] with contrast-enhanced 2nd pass rescue."""
        box = self.layout["detail_panel"]["radar_stats"][dim]
        patch = self.crop_norm(frame, box)

        grade, raw_val, had_digits = self._extract_grade_from_text(ocr_text)
        best_raw = ocr_text
        best_conf = float(ocr_conf)

        # 2nd-pass rescue if Pass 1 failed, lost digits, or had low confidence
        if (not grade) or (not had_digits) or (best_conf < 0.52):
            enh = self._enhance_radar_crop(patch)
            left_crop = patch[:, : max(1, int(patch.shape[1] * 0.58))]
            left_enh = enh[:, : max(1, int(enh.shape[1] * 0.58))]
            rescues = self.ocr.recognize_batch([enh, left_crop, left_enh])

            votes: list[tuple[str, float, str, bool, str]] = []
            if grade:
                votes.append((grade, best_conf, raw_val, had_digits, ocr_text))
            for r_txt, r_conf in rescues:
                rg, rv, rdig = self._extract_grade_from_text(r_txt)
                if rg:
                    votes.append((rg, float(r_conf), rv, rdig, r_txt))

            if votes:
                # Prefer candidates with digits + highest confidence, or consensus letter across passes
                letter_counts: dict[str, int] = {}
                for vg, _, _, _, _ in votes:
                    letter_counts[vg] = letter_counts.get(vg, 0) + 1
                votes.sort(
                    key=lambda x: (
                        int(x[3]),                   # had_digits first
                        letter_counts[x[0]],         # consensus across passes
                        x[1],                        # OCR confidence
                    ),
                    reverse=True,
                )
                grade, best_conf, raw_val, had_digits, best_raw = votes[0]
                # Boost confidence when >=2 independent crops agree on the same letter
                if letter_counts[grade] >= 2 and best_conf < 0.60:
                    best_conf = max(best_conf, 0.62)

        # Only invoke golden S/SS/SSS fallback if OCR still produced NO valid grade letter
        if not grade:
            fb_g = self._gold_glyph_fallback(patch, best_raw)
            if fb_g:
                grade = fb_g
                best_conf = max(best_conf, 0.70)

        return StatValue(
            grade=grade,
            grade_num=grade_to_int(grade),
            raw_value=raw_val,
            ocr_raw=best_raw,
            confidence=round(best_conf, 4),
        )

    def parse_detail_panel(
        self,
        frame: np.ndarray,
        uid: str,
        box_index: int,
        box_num: str,
        box_label: str,
        row: int,
        col: int,
        slot_crop_override: np.ndarray | None = None,
    ) -> KiboRecord:
        """Parse the currently selected Kibo from the right detail panel + slot state."""
        dp = self.layout["detail_panel"]

        # Gather all 10 text crops for ONE batched CRNN forward pass (~20ms!)
        crops = [
            self.crop_norm(frame, dp["name_box"]),
            self.crop_norm(frame, dp["signature_skill_box"]),
            self.crop_norm(frame, dp["total_score_box"]),
            self.crop_norm(frame, dp["level_box"]),
        ]
        for dim in STAT_DIMS:
            crops.append(self.crop_norm(frame, dp["radar_stats"][dim]))

        ocr_results = self.ocr.recognize_batch(crops)
        raw_name, name_conf = ocr_results[0]
        raw_skill, skill_conf = ocr_results[1]
        raw_score, score_conf = ocr_results[2]
        raw_level, _ = ocr_results[3]

        # Parse total score integer
        m_score = _DIGITS_RE.search(raw_score.replace(",", "").replace(" ", ""))
        total_score = int(m_score.group(1)) if m_score else 0

        # Parse level (left number before '/70', note low-res '/70' may merge into '520' or '15')
        lv_clean = raw_level.split("/")[0]
        m_lv = _DIGITS_RE.search(lv_clean)
        level = int(m_lv.group(1)) if m_lv else 0
        if level > 100:
            # Handle merged "5270" / "520" when '/' wasn't seen
            level = int(str(level)[:2]) if int(str(level)[:2]) <= 99 else int(str(level)[:1])

        # Parse 6-dim stats
        stats: dict[str, StatValue] = {}
        warnings: list[str] = []
        all_stats_ok = True
        for i, dim in enumerate(STAT_DIMS):
            st_txt, st_conf = ocr_results[4 + i]
            sv = self._parse_radar_stat(frame, dim, st_txt, st_conf)
            stats[dim] = sv
            if sv.grade_num <= 0 or sv.confidence < 0.45:
                all_stats_ok = False
                warnings.append(f"六维[{dim}]识别低置信度(raw='{st_txt}', conf={sv.confidence:.2f})")

        # Resolve species & growth stage (prefer glow-free clean slot sprite crop for pixel tie-break!)
        slot_crop = (
            slot_crop_override
            if slot_crop_override is not None
            else self.get_slot_sprite_crop(frame, row, col)
        )
        sp = self.species_matcher.match(raw_name, raw_skill, slot_crop=slot_crop)
        if sp.pet_id is None:
            warnings.append(f"物种无法匹配(name='{raw_name}', skill='{raw_skill}')")

        # 4-layer rare detection
        is_shiny, is_starcolor, is_flash, has_unknown_rare, rare_signals = self.detect_rare_badges(frame)
        if sp.name_implies_shiny and not is_shiny:
            is_shiny = True
            rare_signals.append("名称含异色前缀")
        if sp.name_implies_starcolor and not is_starcolor:
            is_starcolor = True
            rare_signals.append("名称含星彩前缀")

        # Lock & deployed status
        is_locked = self.is_detail_locked(frame)
        is_deployed = self.is_slot_deployed(frame, row, col)
        slot_phash = self.get_slot_phash(frame, row, col)

        if total_score <= 0:
            warnings.append(f"总评分数识别异常(raw='{raw_score}')")

        return KiboRecord(
            uid=uid,
            box_index=box_index,
            box_num=box_num,
            box_label=box_label,
            row=row,
            col=col,
            pet_id=sp.pet_id,
            species_name=sp.species_name,
            stage=sp.stage,
            rare_tier=sp.rare_tier,
            evo_group_name=sp.evo_group_name,
            raw_name_ocr=raw_name,
            raw_skill_ocr=raw_skill,
            matched_by=sp.matched_by,
            species_confidence=sp.confidence,
            is_renamed=sp.is_renamed,
            total_grade="",
            total_score=total_score,
            level=level,
            stats=stats,
            stats_valid=all_stats_ok,
            is_shiny=is_shiny,
            is_starcolor=is_starcolor,
            is_flash=is_flash,
            has_unknown_rare_badge=has_unknown_rare,
            rare_signals=rare_signals,
            is_locked=is_locked,
            is_deployed=is_deployed,
            slot_phash=slot_phash,
            parse_warnings=warnings,
        )
