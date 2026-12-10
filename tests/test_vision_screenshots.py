"""Verification test for KiboBoxParser against real in-game screenshots."""

from __future__ import annotations

import glob
import os
import sys
import unittest
from pathlib import Path

import cv2

ORGANIZER_ROOT = Path(__file__).resolve().parents[1]
if str(ORGANIZER_ROOT) not in sys.path:
    sys.path.insert(0, str(ORGANIZER_ROOT))

from src.catalog_builder import load_catalog
from src.vision.parser import KiboBoxParser

SCREENSHOT_DIR = Path(
    os.environ.get("KIBO_TEST_SCREENSHOT_DIR")
    or str(ORGANIZER_ROOT / "tests" / "fixtures" / "screenshots")
)


class TestVisionOnRealScreenshots(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.imgs = sorted(glob.glob(str(SCREENSHOT_DIR / "*.jpg")))
        if len(cls.imgs) < 5:
            raise unittest.SkipTest("Real user screenshots not present on this machine")
        cls.frames = [cv2.imread(p) for p in cls.imgs]
        cls.catalog = load_catalog()
        cls.parser = KiboBoxParser(cls.catalog)

    def test_ui_mode_and_headers(self) -> None:
        expected_modes = ["normal", "normal", "normal", "normal", "release"]
        expected_boxes = ["01", "03", "03", "03", "06"]
        for i, f in enumerate(self.frames[:5]):
            mode = self.parser.detect_ui_mode(f)
            bnum, blabel = self.parser.parse_box_header(f)
            self.assertEqual(mode, expected_modes[i], f"img{i+1} mode mismatch: {mode}")
            self.assertEqual(bnum, expected_boxes[i], f"img{i+1} box_num mismatch: {bnum} ({blabel})")

    def test_grid_occupancy_deployed_and_release_selection(self) -> None:
        # Original 5 screenshots have all 30 slots occupied
        for i, f in enumerate(self.frames[:5]):
            occ = sum(
                1
                for r in range(5)
                for c in range(6)
                if self.parser.is_slot_occupied(f, r, c)
            )
            self.assertEqual(occ, 30, f"img{i+1} occupied count={occ}, expected 30")

        # img2 row 4 cols 1, 2, 4 have deployed character speech-bubbles
        f2 = self.frames[1]
        deployed_r4 = [c for c in range(6) if self.parser.is_slot_deployed(f2, 4, c)]
        self.assertEqual(deployed_r4, [1, 2, 4], f"img2 deployed row4={deployed_r4}")

        # img5 release mode: selected slots are (1,1), (1,2), (1,3), (2,1) and count == 4
        f5 = self.frames[4]
        selected = [
            (r, c)
            for r in range(5)
            for c in range(6)
            if self.parser.is_slot_release_selected(f5, r, c)
        ]
        self.assertEqual(selected, [(1, 1), (1, 2), (1, 3), (2, 1)], f"img5 selected={selected}")
        self.assertEqual(self.parser.parse_release_selected_count(f5), 4)

    def test_release_selection_zero_fp_across_boxes_and_bright_bg(self) -> None:
        import numpy as np

        self.assertIsNotNone(self.parser._release_minus_tpl, "release_minus_badge.png must load")
        # All 3 unselected release-mode boxes (90 slots) must yield 0 selected, even under +25 brightness boost!
        for fn in (
            "media_1796872619556_7dd5b018.jpg",
            "media_1796872748772_0e684367.jpg",
            "media_1796872790269_cf11c9df.jpg",
        ):
            fp = SCREENSHOT_DIR / fn
            if not fp.exists():
                continue
            f = cv2.imread(str(fp))
            for boost in (0, 25):
                test_f = np.clip(f.astype(np.int16) + boost, 0, 255).astype(np.uint8) if boost else f
                fps = [
                    (r, c)
                    for r in range(5)
                    for c in range(6)
                    if self.parser.is_slot_release_selected(test_f, r, c)
                ]
                self.assertEqual(fps, [], f"{fn} (boost=+{boost}) false positives: {fps}")

    def test_grid_and_detail_lock_zero_fp_on_gold_pedestals_and_flames(self) -> None:
        self.assertIsNotNone(self.parser._grid_lock_tpl, "grid_lock_badge.png must load")
        self.assertIsNotNone(self.parser._detail_lock_tpl, "detail_lock_badge.png must load")

        # 1) Grid padlock across ALL 8 real screenshots (240 slots, incl. gold/wood pedestals!)
        gt_grid_locks = {
            "media_1796739435911_dd8f574c.jpg": set(),  # R0C0 gold pedestal must NOT trigger!
            "media_1796739479485_b0fdcadc.jpg": {(0, 2), (0, 4), (2, 2), (2, 3)},
            "media_1796739488939_bc2d5668.jpg": {(0, 2), (0, 4), (2, 2), (2, 3)},
            "media_1796739498594_792ac798.jpg": {(0, 2), (0, 4), (2, 2), (2, 3)},
            "media_1796739553037_137219a2.jpg": set(),
            "media_1796872619556_7dd5b018.jpg": set(),
            "media_1796872748772_0e684367.jpg": {(3, 4), (3, 5), (4, 0), (4, 1), (4, 2), (4, 3), (4, 4)},
            "media_1796872790269_cf11c9df.jpg": {(1, 5), (4, 0)},
        }
        for fn, expected in gt_grid_locks.items():
            fp = SCREENSHOT_DIR / fn
            if not fp.exists():
                continue
            f = cv2.imread(str(fp))
            found = {
                (r, c)
                for r in range(5)
                for c in range(6)
                if self.parser.is_slot_locked_grid(f, r, c)
            }
            self.assertEqual(found, expected, f"Grid lock mismatch on {fn}: {found} != {expected}")

        # 2) Detail lock must reject unlocked button even with bright orange/gold flame bleeding at edges
        f_unlocked = self.frames[0].copy()
        h, w = f_unlocked.shape[:2]
        lb = self.parser.layout["detail_panel"]["lock_button_box"]
        x1, y1, x2, y2 = int(lb[0] * w), int(lb[1] * h), int(lb[2] * w), int(lb[3] * h)
        f_unlocked[y1:y2, max(x1, x2 - 7) : x2] = (30, 190, 255)  # bright flame edge
        f_unlocked[y1 : min(y2, y1 + 5), x1:x2] = (255, 255, 255)  # bright glow top
        self.assertFalse(self.parser.is_detail_locked(f_unlocked))

        # 3) Detail lock at 4K scale (unlocked=False, locked=True)
        f1_4k = cv2.resize(self.frames[0], (3840, 2160), interpolation=cv2.INTER_CUBIC)
        f2_4k = cv2.resize(self.frames[1], (3840, 2160), interpolation=cv2.INTER_CUBIC)
        self.assertFalse(self.parser.is_detail_locked(f1_4k))
        self.assertTrue(self.parser.is_detail_locked(f2_4k))

    def test_detail_panel_all_5_screenshots(self) -> None:
        cases = [
            # (idx, row, col, pet_id, name, score, locked, shiny, star, flash, grades_6d)
            (0, 0, 3, 500005, "火灵仔", 3271, False, False, False, False, ("A", "B", "D", "C", "B", "B")),
            (1, 0, 2, 500120, "哈加",   6689, True,  True,  False, False, ("C", "C", "D", "D", "S", "S")),
            (2, 2, 3, 500092, "伶牙狼", 3844, True,  False, True,  False, ("C", "B", "B", "D", "C", "A")),
            (3, 2, 2, 500065, "风剪鹰", 8297, True,  False, False, True,  ("D", "A", "B", "B", "D", "B")),
            (4, 1, 3, 500051, "岩甲蜥", 4704, False, False, False, False, ("C", "A", "C", "D", "B", "B")),
        ]
        for idx, row, col, pid, sp_name, score, locked, shiny, star, flash, g6 in cases:
            f = self.frames[idx]
            bnum, blabel = self.parser.parse_box_header(f)
            rec = self.parser.parse_detail_panel(
                f, uid=f"B{bnum}_R{row}_C{col}", box_index=idx, box_num=bnum, box_label=blabel, row=row, col=col
            )
            print(
                f"  [img{idx+1}] id={rec.pet_id} {rec.species_name} (by={rec.matched_by}, conf={rec.species_confidence}) "
                f"score={rec.total_score} lock={rec.is_locked} rare=({rec.is_shiny},{rec.is_starcolor},{rec.is_flash}) "
                f"signals={rec.rare_signals} 6d={rec.grade_summary()} valid={rec.stats_valid}"
            )
            self.assertEqual(rec.pet_id, pid, f"img{idx+1} pet_id")
            self.assertEqual(rec.species_name, sp_name, f"img{idx+1} species_name")
            self.assertEqual(rec.total_score, score, f"img{idx+1} score")
            self.assertEqual(rec.is_locked, locked, f"img{idx+1} lock")
            self.assertEqual(rec.is_shiny, shiny, f"img{idx+1} shiny")
            self.assertEqual(rec.is_starcolor, star, f"img{idx+1} starcolor")
            self.assertEqual(rec.is_flash, flash, f"img{idx+1} flash")
            self.assertFalse(rec.has_unknown_rare_badge, f"img{idx+1} unexpected unknown badge")
            self.assertTrue(rec.stats_valid, f"img{idx+1} stats_valid=False warnings={rec.parse_warnings}")
            parsed_6d = tuple(rec.stats[d].grade for d in ("hp", "atk", "def", "brk", "crit", "overlimit"))
            self.assertEqual(parsed_6d, g6, f"img{idx+1} 6d mismatch: {parsed_6d} vs {g6}")

    def test_renamed_kibo_still_matches_exact_species_and_stage(self) -> None:
        # Simulate a player renaming 岩甲蜥 to "小石头宝宝" while signature skill is still "岩甲突击"
        m = self.parser.species_matcher.match("小石头宝宝", "岩甲突击")
        self.assertEqual(m.pet_id, 500051)
        self.assertEqual(m.species_name, "岩甲蜥")
        self.assertEqual(m.stage, 1)
        self.assertTrue(m.is_renamed)

        # Simulate stage 2 穿甲蜥 renamed to "大石头"
        m2 = self.parser.species_matcher.match("大石头", "穿甲突击")
        self.assertEqual(m2.pet_id, 500052)
        self.assertEqual(m2.species_name, "穿甲蜥")
        self.assertEqual(m2.stage, 2)

        # Regression: rare CJK char '哞' misread as '峰' ("焰峰啥" / "焰峰冲击") ties 500244 vs 500245 ->
        # without slot_crop, safely returns None (never guess wrong stage!);
        # with slot_crop (from img1 R0C0), pixel tie-breaker resolves exact 500244 焰哞哞!
        m3_no_crop = self.parser.species_matcher.match("焰峰啥", "焰峰冲击")
        self.assertIsNone(m3_no_crop.pet_id)
        slot_crop_00 = self.parser.get_slot_sprite_crop(self.frames[0], 0, 0)
        m3 = self.parser.species_matcher.match("焰峰啥", "焰峰冲击", slot_crop=slot_crop_00)
        self.assertEqual(m3.pet_id, 500244)
        self.assertEqual(m3.species_name, "焰哞哞")
        self.assertEqual(m3.matched_by, "skill+pixel")

        # Regression: 萤萤 (500365) tiny sprite tie-break when '萤萤之舞' misread as '董萤之舞'
        run3_y = ORGANIZER_ROOT / "runs" / "20261210_103731" / "thumbs" / "B16_R2_C1.png"
        if run3_y.exists():
            m4 = self.parser.species_matcher.match("董", "董萤之舞", slot_crop=cv2.imread(str(run3_y)))
            self.assertEqual(m4.pet_id, 500365)
            self.assertEqual(m4.species_name, "萤萤")
            self.assertEqual(m4.matched_by, "skill+pixel")

    def test_slot_pill_score_cross_check(self) -> None:
        # Verify slot pill score OCR matches right-panel score on img1 R0C3 (3271) & img2 R0C2 (6689)
        self.assertEqual(self.parser.parse_slot_pill_score(self.frames[0], 0, 3), 3271)
        self.assertEqual(self.parser.parse_slot_pill_score(self.frames[1], 0, 2), 6689)

    def test_release_mode_status_banners_all_3_boxes(self) -> None:
        # Test against 3 real release-mode screenshots covering 家园中 / 出战中 / 骑乘中 / 特殊 (90 slots total!)
        cases = [
            (
                "media_1796872619556_7dd5b018.jpg",
                {
                    (2, 5): "家园中",
                    (3, 0): "家园中",
                    (3, 2): "家园中",
                    (4, 4): "家园中",
                    (4, 5): "家园中",
                },
            ),
            (
                "media_1796872748772_0e684367.jpg",
                {
                    (0, 1): "家园中",
                    (0, 5): "家园中",
                    (2, 2): "家园中",
                    (3, 3): "家园中",
                    (4, 0): "出战中",
                    (4, 1): "家园中",
                    (4, 4): "骑乘中",
                },
            ),
            (
                "media_1796872790269_cf11c9df.jpg",
                {
                    (0, 1): "家园中",
                    (0, 2): "家园中",
                    (1, 3): "骑乘中",
                    (1, 4): "家园中",
                    (2, 0): "特殊奇波",
                    (2, 1): "特殊奇波",
                    (3, 4): "家园中",
                    (4, 5): "家园中",
                },
            ),
        ]
        for fn, expected in cases:
            fp = SCREENSHOT_DIR / fn
            if not fp.exists():
                continue
            f = cv2.imread(str(fp))
            self.assertEqual(self.parser.detect_ui_mode(f), "release", fn)
            found = {}
            for r in range(5):
                for c in range(6):
                    st = self.parser.detect_release_status_banner(f, r, c)
                    if st:
                        found[(r, c)] = st
            print(f"  [{fn}] detected {len(found)} status banners: {found}")
            self.assertEqual(found, expected, f"Mismatch on {fn}")

    def test_radar_letter_only_and_no_false_s_to_ss(self) -> None:
        # Regression: occluded digits leaving "D", "A", "C%(", "A%(" still extract valid grade
        for raw, expected in [
            ("D", "D"),
            ("A", "A"),
            ("C%(", "C"),
            ("A%(", "A"),
            ("S338", "S"),
            ("SS 5,404", "SS"),
            ("SSS 300", "SSS"),
        ]:
            g, _, _ = self.parser._extract_grade_from_text(raw)
            self.assertEqual(g, expected, f"raw={raw!r} -> {g!r} != {expected!r}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
