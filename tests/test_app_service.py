"""Unit tests for Milestone 1 architecture: paths, rules_store, manual overrides, and KiboOrganizerService."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ORGANIZER_ROOT = Path(__file__).resolve().parents[1]
if str(ORGANIZER_ROOT) not in sys.path:
    sys.path.insert(0, str(ORGANIZER_ROOT))

from src.app_service import KiboOrganizerService
from src.catalog_builder import load_catalog
from src.models import KiboRecord, STAT_DIMS, StatValue, grade_to_int
from src.paths import (
    get_app_dir,
    get_catalog_path,
    get_default_rules_path,
    get_pixel_icons_dir,
    get_runs_dir,
    get_templates_dir,
    get_user_rules_path,
)
from src.planner import plan_organization
from src.rules_store import (
    apply_preset_to_rules,
    detect_active_preset,
    load_effective_rules,
    load_yaml_file,
    merge_rules,
    sanitize_rules,
    save_user_rules,
)


def _mk_rec(
    uid: str,
    pet_id: int,
    name: str,
    score: int,
    grades: tuple[str, str, str, str, str, str],
    *,
    is_shiny: bool = False,
    is_locked: bool = False,
    is_deployed: bool = False,
    deploy_status: str = "",
) -> KiboRecord:
    return KiboRecord(
        uid=uid,
        box_index=0,
        box_num="01",
        box_label="01 Test",
        row=0,
        col=0,
        pet_id=pet_id,
        species_name=name,
        stage=1,
        rare_tier=3,
        species_confidence=1.0,
        total_score=score,
        level=1,
        stats={d: StatValue(grade=g, grade_num=grade_to_int(g), confidence=0.95) for d, g in zip(STAT_DIMS, grades)},
        stats_valid=True,
        is_shiny=is_shiny,
        is_locked=is_locked,
        is_deployed=is_deployed,
        deploy_status=deploy_status,
    )


class TestPathsAndRulesStore(unittest.TestCase):
    def test_bundled_paths_exist(self) -> None:
        self.assertTrue(get_catalog_path().exists())
        self.assertTrue(get_default_rules_path().exists())
        self.assertTrue(get_templates_dir().is_dir())
        self.assertTrue(get_pixel_icons_dir().is_dir())

    def test_merge_rules_preserves_user_edits_and_adds_new_builtin_protections(self) -> None:
        shipped = {
            "strategy": {
                "recommended_fodder_top_k": 3,
                "recommended_fodder_min_grade": "A",
                "non_recommended_fodder_top_k": 2,
                "non_recommended_fodder_min_grade": "S",
                "exclude_special_from_anchor": True,  # new key in newer app version
            },
            "whitelist": {
                "mythical_names": ["柯瑞夏", "新幻兽"],
                "char_and_story_names": ["乌尔"],
                "uncatchable_egg_names": ["小芽狐", "雪球"],  # newly discovered egg-only
                "custom_names": [],
                "custom_pet_ids": [],
                "exclude_names": [],
            },
        }
        old_user = {
            "strategy": {
                "recommended_fodder_top_k": 5,  # user customized
            },
            "whitelist": {
                "mythical_names": ["柯瑞夏"],
                "char_and_story_names": ["乌尔"],
                "uncatchable_egg_names": ["小芽狐"],
                "custom_names": ["小雪狼"],
                "custom_pet_ids": [500020],
                "exclude_names": ["乌尔"],
            },
        }
        merged = merge_rules(shipped, old_user)
        # User strategy override preserved; new default key inherited
        self.assertEqual(merged["strategy"]["recommended_fodder_top_k"], 5)
        self.assertTrue(merged["strategy"]["exclude_special_from_anchor"])
        # Newly shipped built-in protections automatically unioned in
        self.assertIn("新幻兽", merged["whitelist"]["mythical_names"])
        self.assertIn("雪球", merged["whitelist"]["uncatchable_egg_names"])
        # User custom & exclude lists preserved verbatim
        self.assertEqual(merged["whitelist"]["custom_names"], ["小雪狼"])
        self.assertEqual(merged["whitelist"]["custom_pet_ids"], [500020])
        self.assertEqual(merged["whitelist"]["exclude_names"], ["乌尔"])

    def test_presets_roundtrip_and_detect(self) -> None:
        base = sanitize_rules(load_yaml_file(get_default_rules_path()))
        self.assertEqual(detect_active_preset(base["strategy"]), "plan2")
        for pid in ("plan1", "plan2", "plan3", "plan4"):
            updated = apply_preset_to_rules(base, pid)
            self.assertEqual(detect_active_preset(updated["strategy"]), pid)

        custom = apply_preset_to_rules(base, "plan2")
        custom["strategy"]["recommended_fodder_top_k"] = 5
        self.assertEqual(detect_active_preset(custom["strategy"]), "custom")


class TestManualOverridesAndService(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="kibo_svc_test_"))
        self._old_env = os.environ.get("KIBO_APP_DIR")
        os.environ["KIBO_APP_DIR"] = str(self._tmp)

        # Copy read-only assets/data/ui_layout into isolated portable directory
        shutil.copytree(ORGANIZER_ROOT / "data", self._tmp / "data")
        shutil.copytree(ORGANIZER_ROOT / "assets", self._tmp / "assets")
        (self._tmp / "config").mkdir(parents=True, exist_ok=True)
        shutil.copy2(ORGANIZER_ROOT / "config" / "ui_layout.yaml", self._tmp / "config" / "ui_layout.yaml")

        # Seed a realistic sample scan run inside isolated runs/
        self.run_id = "20261210_999999"
        run_dir = self._tmp / "runs" / self.run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        recs = [
            _mk_rec("B01_R0_C0", 500005, "火灵仔", 8000, ("B", "S", "B", "B", "B", "B")),  # BEST
            _mk_rec("B01_R0_C1", 500005, "火灵仔", 5500, ("S", "C", "D", "D", "D", "D")),  # FODDER (HP S >= S)
            _mk_rec("B01_R0_C2", 500005, "火灵仔", 4800, ("D", "B", "D", "D", "D", "D")),  # RELEASE
            _mk_rec("B01_R0_C3", 500005, "火灵仔", 4200, ("D", "D", "D", "D", "D", "D"), is_shiny=True),  # RARE
            _mk_rec("B01_R0_C4", 500020, "小雪狼", 4500, ("C", "B", "C", "C", "B", "C")),  # BEST 小雪狼
            _mk_rec("B01_R0_C5", 500020, "小雪狼", 4000, ("D", "D", "D", "D", "D", "D")),  # RELEASE 小雪狼
            _mk_rec("B01_R1_C0", 500005, "火灵仔", 3900, ("D", "D", "D", "D", "D", "D"), is_deployed=True, deploy_status="家园中"),
        ]
        (run_dir / "scan.json").write_text(
            json.dumps(
                {
                    "scanned_at": "2026-12-10 17:00:00",
                    "count": len(recs),
                    "boxes": [{"box_index": 0, "box_num": "01", "box_label": "01 Test", "grid_phash": "0" * 16}],
                    "records": [r.to_dict() for r in recs],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        self.svc = KiboOrganizerService()

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("KIBO_APP_DIR", None)
        else:
            os.environ["KIBO_APP_DIR"] = self._old_env
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_first_launch_bootstraps_user_rules_and_catalog_items(self) -> None:
        self.assertEqual(get_app_dir(), self._tmp.resolve())
        self.assertFalse(get_user_rules_path().exists())

        env = self.svc.get_environment_status()
        self.assertEqual(env["catalog_codex_count"], 215)
        self.assertEqual(env["active_preset"], "plan2")
        self.assertTrue(get_user_rules_path().exists())

        items = self.svc.get_catalog_items()
        self.assertEqual(len(items), 215)
        snow_wolf = next(x for x in items if x["name"] == "小雪狼")
        self.assertEqual(snow_wolf["pet_id"], 500020)
        self.assertTrue(snow_wolf["pixel_icon"].endswith(".webp"))

    def test_preview_rules_does_not_save_and_shows_exact_delta(self) -> None:
        # Initially 小雪狼 B01_R0_C5 and 火灵仔 B01_R0_C2 are RELEASE (2 total)
        detail = self.svc.get_run_detail(self.run_id)
        self.assertEqual(detail["summary"]["release"], 2)

        # Preview adding 小雪狼 to custom_names -> release should drop 2 -> 1 without saving!
        prev = self.svc.preview_rules({"whitelist": {"custom_names": ["小雪狼"]}}, run_id=self.run_id)
        self.assertEqual(prev["summary_before"]["release"], 2)
        self.assertEqual(prev["summary_after"]["release"], 1)
        self.assertEqual(prev["delta"]["release"], -1)

        # Verify actual saved rules were NOT mutated by preview
        rules_now = self.svc.get_rules()["rules"]
        self.assertEqual(rules_now["whitelist"]["custom_names"], [])

        # Preview switching to Plan 4 (non-recommended NONE) -> B01_R0_C1 (HP S) becomes RELEASE (2 -> 3)
        prev_p4 = self.svc.preview_rules(
            {"strategy": {"non_recommended_fodder_min_grade": "NONE", "non_recommended_fodder_top_k": 0}},
            run_id=self.run_id,
        )
        self.assertEqual(prev_p4["summary_after"]["release"], 3)
        self.assertEqual(prev_p4["active_preset"], "plan4")

    def test_manual_override_keep_and_rule1_safety_block(self) -> None:
        # 1) Manual KEEP on a RELEASE Kibo succeeds and persists across replan!
        res = self.svc.set_manual_override(self.run_id, "B01_R0_C2", "KEEP")
        self.assertTrue(res["ok"])
        self.assertEqual(res["decision"]["action"], "KEEP")
        self.assertEqual(res["decision"]["category"], "MANUAL_KEEP")
        self.assertEqual(res["summary"]["release"], 1)

        # Re-planning still honors overrides.json
        rep = self.svc.replan_run(self.run_id)
        self.assertEqual(rep["summary"]["release"], 1)
        self.assertEqual(rep["overrides"], {"B01_R0_C2": "KEEP"})

        # Clear override -> back to RELEASE (2)
        clr = self.svc.set_manual_override(self.run_id, "B01_R0_C2", "")
        self.assertTrue(clr["ok"])
        self.assertEqual(clr["decision"]["action"], "RELEASE")
        self.assertEqual(clr["summary"]["release"], 2)

        # 2) Attempting manual RELEASE on a RARE shiny or DEPLOYED Kibo is HARD-BLOCKED!
        bad_rare = self.svc.set_manual_override(self.run_id, "B01_R0_C3", "RELEASE")
        self.assertFalse(bad_rare["ok"])
        self.assertIn("禁止", bad_rare["error"])

        bad_dep = self.svc.set_manual_override(self.run_id, "B01_R1_C0", "RELEASE")
        self.assertFalse(bad_dep["ok"])
        self.assertIn("禁止", bad_dep["error"])

        # Even calling plan_organization directly with malicious RELEASE override on RARE ignores it!
        cat = load_catalog()
        rules = load_effective_rules(catalog=cat)
        recs = [KiboRecord.from_dict(r) for r in self.svc.get_run_detail(self.run_id)["records"]]
        decs = {d.uid: d for d in plan_organization(recs, cat, rules, manual_overrides={"B01_R0_C3": "RELEASE"})}
        self.assertEqual(decs["B01_R0_C3"].action, "KEEP")

    def test_run_listing_and_safe_delete(self) -> None:
        runs = self.svc.list_runs()
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["run_id"], self.run_id)

        # Reject path traversal on delete_run!
        with self.assertRaises(ValueError):
            self.svc.delete_run("../config")

        # Valid deletion works cleanly
        del_res = self.svc.delete_run(self.run_id)
        self.assertTrue(del_res["ok"])
        self.assertEqual(self.svc.list_runs(), [])

    def test_ocr_engine_supports_rapidocr_1_2_and_1_4_apis(self) -> None:
        import numpy as np
        from src.vision.ocr_engine import OCREngine

        dummy = np.full((32, 96, 3), 240, dtype=np.uint8)

        # Real engine smoke check (exercises whatever rapidocr-onnxruntime version is installed)
        txt, conf = OCREngine.get().recognize_one(dummy)
        self.assertIsInstance(txt, str)
        self.assertIsInstance(conf, float)

        # Explicit compat check for RapidOCR 1.4.x (`text_rec`) and 1.2.x/1.3.x (`text_recognizer`)
        eng = object.__new__(OCREngine)

        class _Fake14:
            def text_rec(self, imgs):
                return [("火灵仔", 0.99) for _ in imgs], 0.01

        eng._ocr = _Fake14()
        self.assertEqual(eng.recognize_batch([dummy]), [("火灵仔", 0.99)])

        class _Fake12:
            def text_recognizer(self, imgs):
                return [("岩甲蜥", 0.97) for _ in imgs], 0.01

        eng._ocr = _Fake12()
        self.assertEqual(eng.recognize_batch([dummy]), [("岩甲蜥", 0.97)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
