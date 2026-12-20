"""Comprehensive unit tests for planner.py (Rules 1, 2, 3, Top-3, locking, fail-safe)."""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

ORGANIZER_ROOT = Path(__file__).resolve().parents[1]
if str(ORGANIZER_ROOT) not in sys.path:
    sys.path.insert(0, str(ORGANIZER_ROOT))

from src.catalog_builder import load_catalog
from src.models import KiboRecord, STAT_DIMS, StatValue, grade_to_int
from src.paths import get_default_rules_path
from src.planner import plan_organization
from src.rules_store import load_yaml_file, sanitize_rules


def make_kibo(
    uid: str,
    pet_id: int | None,
    name: str,
    score: int,
    grades: tuple[str, str, str, str, str, str],
    *,
    stage: int = 1,
    rare_tier: int = 3,
    is_locked: bool = False,
    is_deployed: bool = False,
    deploy_status: str = "",
    is_shiny: bool = False,
    is_starcolor: bool = False,
    is_flash: bool = False,
    has_unknown_rare: bool = False,
    stats_valid: bool = True,
    box_num: str = "01",
    species_conf: float = 1.0,
) -> KiboRecord:
    stats = {}
    for d, g in zip(STAT_DIMS, grades):
        stats[d] = StatValue(grade=g, grade_num=grade_to_int(g), confidence=0.9)
    return KiboRecord(
        uid=uid,
        box_index=0,
        box_num=box_num,
        box_label=f"{box_num} Test",
        row=0,
        col=0,
        pet_id=pet_id,
        species_name=name,
        stage=stage,
        rare_tier=rare_tier,
        species_confidence=species_conf,
        total_score=score,
        level=1,
        stats=stats,
        stats_valid=stats_valid,
        is_shiny=is_shiny,
        is_starcolor=is_starcolor,
        is_flash=is_flash,
        has_unknown_rare_badge=has_unknown_rare,
        is_locked=is_locked,
        is_deployed=is_deployed,
        deploy_status=deploy_status,
    )


class TestPlanner(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = load_catalog()
        # Always test against shipped default_rules.yaml, independent of user's local edits in config/
        cls.rules = sanitize_rules(load_yaml_file(get_default_rules_path()))

    def test_rule1_never_release_unlocked_rare_or_whitelist_and_auto_lock(self) -> None:
        recs = [
            # Strongest normal 火灵仔
            make_kibo("N_BEST", 500005, "火灵仔", 9000, ("S", "S", "S", "S", "S", "S"), is_locked=False),
            # Weaker unlocked 闪光 / 异色 / 星彩 / 未知稀有徽章 -> ALL MUST KEEP & NEED_LOCK!
            make_kibo("FLASH", 500005, "火灵仔", 3000, ("F", "F", "F", "F", "F", "F"), is_flash=True),
            make_kibo("SHINY", 500005, "火灵仔", 3000, ("F", "F", "F", "F", "F", "F"), is_shiny=True),
            make_kibo("STAR", 500005, "火灵仔", 3000, ("F", "F", "F", "F", "F", "F"), is_starcolor=True),
            make_kibo("UNK_R", 500005, "火灵仔", 3000, ("F", "F", "F", "F", "F", "F"), has_unknown_rare=True),
            # Mythical beasts (星云伊欧 rare=9, 柯瑞夏 rare=8) unlocked & low stats -> MUST KEEP & NEED_LOCK!
            make_kibo("MYTH1", 500220, "星云伊欧", 4000, ("D", "D", "D", "D", "D", "D"), rare_tier=9),
            make_kibo("MYTH2", 500220, "星云伊欧", 3000, ("F", "F", "F", "F", "F", "F"), rare_tier=9),
            # Uncatchable egg-only starter (小芽狐) unlocked duplicates -> ALL MUST KEEP & NEED_LOCK!
            make_kibo("EGG1", 500258, "小芽狐", 5000, ("B", "B", "B", "B", "B", "B"), rare_tier=5),
            make_kibo("EGG2", 500258, "小芽狐", 3000, ("F", "F", "F", "F", "F", "F"), rare_tier=5),
            # Character exclusive (乌尔) unlocked -> MUST KEEP & NEED_LOCK!
            make_kibo("CHAR1", 500072, "乌尔", 3000, ("F", "F", "F", "F", "F", "F"), rare_tier=4),
            # Normal trash 火灵仔 -> RELEASE!
            make_kibo("TRASH", 500005, "火灵仔", 3000, ("F", "F", "F", "F", "F", "F")),
        ]
        decs = {d.uid: d for d in plan_organization(recs, self.catalog, self.rules)}
        for uid in ("N_BEST", "FLASH", "SHINY", "STAR", "UNK_R", "MYTH1", "MYTH2", "EGG1", "EGG2", "CHAR1"):
            self.assertEqual(decs[uid].action, "KEEP", f"{uid} must be KEEP")
            # Default config now disables auto-locking kept kibos!
            self.assertFalse(decs[uid].need_lock, f"{uid} should not auto-lock by default")
        self.assertEqual(decs["TRASH"].action, "RELEASE")
        self.assertFalse(decs["TRASH"].need_lock)

        # Verify opt-in auto_lock_kept_kibos=True still sets need_lock properly
        rules_lock = copy.deepcopy(self.rules)
        rules_lock["strategy"]["auto_lock_kept_kibos"] = True
        decs_lock = {d.uid: d for d in plan_organization(recs, self.catalog, rules_lock)}
        for uid in ("N_BEST", "FLASH", "SHINY", "STAR", "UNK_R", "MYTH1", "MYTH2", "EGG1", "EGG2", "CHAR1"):
            self.assertTrue(decs_lock[uid].need_lock, f"{uid} must need_lock when opt-in enabled")

    def test_rule2_distinct_growth_stages_keep_at_least_one_each(self) -> None:
        # 岩甲蜥 (stage 1, 500051), 穿甲蜥 (stage 2, 500052), 钻山蜥 (stage 3, 500053)
        recs = [
            make_kibo("ST1_ONLY", 500051, "岩甲蜥", 3200, ("F", "F", "F", "F", "F", "F"), stage=1),
            make_kibo("ST2_BEST", 500052, "穿甲蜥", 6000, ("B", "B", "B", "B", "B", "B"), stage=2),
            make_kibo("ST2_WEAK", 500052, "穿甲蜥", 4000, ("D", "D", "D", "D", "D", "D"), stage=2),
            make_kibo("ST3_ONLY", 500053, "钻山蜥", 9000, ("S", "S", "S", "S", "S", "S"), stage=3),
        ]
        decs = {d.uid: d for d in plan_organization(recs, self.catalog, self.rules)}
        # Stage 1 has only 1 -> must KEEP even though stage 3 has much higher stats!
        self.assertEqual(decs["ST1_ONLY"].action, "KEEP")
        # Stage 2 keeps best, releases weaker
        self.assertEqual(decs["ST2_BEST"].action, "KEEP")
        self.assertEqual(decs["ST2_WEAK"].action, "RELEASE")
        # Stage 3 keeps its only one
        self.assertEqual(decs["ST3_ONLY"].action, "KEEP")

    def test_rule3_top3_potential_training_fodder_per_dimension(self) -> None:
        # 500005 火灵仔 recommended_dims = ['overlimit', 'atk'].
        # Best 火灵仔: overlimit=SSS (rec_sum=14), ATK=B, all others A
        recs = [
            make_kibo("BEST", 500005, "火灵仔", 8000, ("A", "B", "A", "A", "A", "SSS")),
            # 5 candidates with ATK > B:
            make_kibo("ATK_1_SSS", 500005, "火灵仔", 5000, ("D", "SSS", "D", "D", "D", "D")),
            make_kibo("ATK_2_SS",  500005, "火灵仔", 5200, ("D", "SS",  "D", "D", "D", "D")),
            make_kibo("ATK_3_S_H", 500005, "火灵仔", 5500, ("D", "S",   "D", "D", "D", "D")),
            make_kibo("ATK_4_S_L", 500005, "火灵仔", 4800, ("D", "S",   "D", "D", "D", "D")),  # 4th -> RELEASE!
            make_kibo("ATK_5_A",   500005, "火灵仔", 5900, ("D", "A",   "D", "D", "D", "D")),  # 5th -> RELEASE!
            # A rare shiny with ATK SSS (rec_sum=13 < 14) should NOT steal a Top-3 slot from normal training fodder!
            make_kibo("RARE_ATK",  500005, "火灵仔", 6000, ("A", "SSS", "A", "A", "A", "C"), is_shiny=True),
            # One candidate beating HP (SS > A) -> KEEP as HP Top-1!
            make_kibo("HP_1_SS",   500005, "火灵仔", 4200, ("SS", "D",  "D", "D", "D", "D")),
            # Dominated on all 6 dims by both BEST and RARE_ATK -> RELEASE!
            make_kibo("DOMINATED", 500005, "火灵仔", 7900, ("A", "B", "A", "A", "A", "C")),
        ]
        decs = {d.uid: d for d in plan_organization(recs, self.catalog, self.rules)}

        for uid in ("BEST", "ATK_1_SSS", "ATK_2_SS", "ATK_3_S_H", "RARE_ATK", "HP_1_SS"):
            self.assertEqual(decs[uid].action, "KEEP", f"{uid} should KEEP")

        for uid in ("ATK_4_S_L", "ATK_5_A", "DOMINATED"):
            self.assertEqual(decs[uid].action, "RELEASE", f"{uid} should RELEASE")

    def test_deployed_and_low_confidence_never_released(self) -> None:
        recs = [
            make_kibo("BEST", 500005, "火灵仔", 9000, ("S", "S", "S", "S", "S", "S")),
            make_kibo("DEPLOYED", 500005, "火灵仔", 3000, ("F", "F", "F", "F", "F", "F"), is_deployed=True),
            make_kibo("BAD_OCR", 500005, "火灵仔", 3000, ("F", "F", "", "F", "F", "F"), stats_valid=False),
            make_kibo("UNK_SP", None, "", 3000, ("F", "F", "F", "F", "F", "F"), species_conf=0.0),
        ]
        decs = {d.uid: d for d in plan_organization(recs, self.catalog, self.rules)}
        self.assertEqual(decs["DEPLOYED"].action, "KEEP")
        self.assertEqual(decs["BAD_OCR"].action, "REVIEW")
        self.assertEqual(decs["UNK_SP"].action, "REVIEW")
        self.assertFalse(decs["BAD_OCR"].need_lock)

    def test_repeated_run_idempotency(self) -> None:
        # After run 1 locks BEST + top 3 ATK fodder, run 2 should NOT keep 3 more fodder!
        recs = [
            make_kibo("BEST", 500005, "火灵仔", 8000, ("A", "B", "A", "A", "A", "A"), is_locked=True),
            make_kibo("OLD_1", 500005, "火灵仔", 5500, ("D", "SS", "D", "D", "D", "D"), is_locked=True),
            make_kibo("OLD_2", 500005, "火灵仔", 5400, ("D", "SS", "D", "D", "D", "D"), is_locked=True),
            make_kibo("OLD_3", 500005, "火灵仔", 5300, ("D", "S",  "D", "D", "D", "D"), is_locked=True),
            make_kibo("NEW_WEAK_S", 500005, "火灵仔", 4000, ("D", "S", "D", "D", "D", "D"), is_locked=False),
            make_kibo("NEW_STRONG_SSS", 500005, "火灵仔", 5000, ("D", "SSS", "D", "D", "D", "D"), is_locked=False),
        ]
        decs = {d.uid: d for d in plan_organization(recs, self.catalog, self.rules)}
        # NEW_STRONG_SSS enters Top-3 -> KEEP!
        self.assertEqual(decs["NEW_STRONG_SSS"].action, "KEEP")
        # OLD_3 is pushed to #4, but since it's already locked by user/previous run -> still KEEP (never unlock/release!)
        self.assertEqual(decs["OLD_3"].action, "KEEP")
        # NEW_WEAK_S is #5 -> RELEASE!
        self.assertEqual(decs["NEW_WEAK_S"].action, "RELEASE")

    def test_duplicate_uid_raises_error(self) -> None:
        recs = [
            make_kibo("B19_R2_C1", 500557, "小黑小白", 5947, ("D", "B", "B", "A", "C", "B")),
            make_kibo("B19_R2_C1", 500092, "伶牙狼",   3308, ("C", "B", "D", "C", "B", "D")),
        ]
        with self.assertRaises(ValueError):
            plan_organization(recs, self.catalog, self.rules)

    def test_catalog_recommended_dims_populated(self) -> None:
        kibos = self.catalog["kibos"]
        # 500005 火灵仔: attrRecommend = '229|1' -> ['overlimit', 'atk']
        self.assertEqual(kibos["500005"]["recommended_dims"], ["overlimit", "atk"])
        # 500001 迅狼: attrRecommend = '7|1' -> ['crit', 'atk']
        self.assertEqual(kibos["500001"]["recommended_dims"], ["crit", "atk"])
        # At least 200 codex Kibos have non-empty recommended_dims
        non_empty = sum(1 for k in kibos.values() if k.get("in_codex") and k.get("recommended_dims"))
        self.assertGreater(non_empty, 200)

    def test_plan2_recommended_and_non_recommended_thresholds(self) -> None:
        # 500005 火灵仔 recommended_dims = ['overlimit', 'atk']; HP/DEF/BRK/CRIT are non-recommended
        # Plan 2 default: recommended >= A Top-3; non-recommended >= S Top-2
        recs = [
            make_kibo("BEST", 500005, "火灵仔", 7000, ("D", "D", "D", "D", "D", "SSS")),
            # Recommended dim (atk): B (< A) should RELEASE; 3x A/S should KEEP; 4th A should RELEASE
            make_kibo("ATK_LOW_B", 500005, "火灵仔", 4000, ("F", "B", "F", "F", "F", "F")),
            make_kibo("ATK_1_S",   500005, "火灵仔", 4500, ("F", "S", "F", "F", "F", "F")),
            make_kibo("ATK_2_A_H", 500005, "火灵仔", 4400, ("F", "A", "F", "F", "F", "F")),
            make_kibo("ATK_3_A_M", 500005, "火灵仔", 4300, ("F", "A", "F", "F", "F", "F")),
            make_kibo("ATK_4_A_L", 500005, "火灵仔", 4200, ("F", "A", "F", "F", "F", "F")),
            # Non-recommended dim (hp): A (< S) should RELEASE; Top-2 >= S should KEEP; 3rd S should RELEASE
            make_kibo("HP_LOW_A",  500005, "火灵仔", 4600, ("A", "F", "F", "F", "F", "F")),
            make_kibo("HP_1_SS",   500005, "火灵仔", 4500, ("SS", "F", "F", "F", "F", "F")),
            make_kibo("HP_2_S_H",  500005, "火灵仔", 4400, ("S", "F", "F", "F", "F", "F")),
            make_kibo("HP_3_S_L",  500005, "火灵仔", 4300, ("S", "F", "F", "F", "F", "F")),
        ]
        decs = {d.uid: d for d in plan_organization(recs, self.catalog, self.rules)}
        for uid in ("BEST", "ATK_1_S", "ATK_2_A_H", "ATK_3_A_M", "HP_1_SS", "HP_2_S_H"):
            self.assertEqual(decs[uid].action, "KEEP", f"{uid} should KEEP under Plan 2")
        for uid in ("ATK_LOW_B", "ATK_4_A_L", "HP_LOW_A", "HP_3_S_L"):
            self.assertEqual(decs[uid].action, "RELEASE", f"{uid} should RELEASE under Plan 2")

    def test_cover_rare_variant_training(self) -> None:
        # Normal BEST has ATK=S, Rare (异色) has lower score and ATK=C.
        # Normal fodder FOD_A has ATK=A (worse than BEST S, but >= A and > Rare C!).
        recs = [
            make_kibo("N_BEST", 500005, "火灵仔", 8500, ("B", "S", "B", "B", "B", "B")),
            make_kibo("RARE_C", 500005, "火灵仔", 6000, ("D", "C", "D", "D", "D", "D"), is_shiny=True),
            make_kibo("FOD_A",  500005, "火灵仔", 5000, ("F", "A", "F", "F", "F", "F")),
            make_kibo("FOD_B",  500005, "火灵仔", 5100, ("F", "B", "F", "F", "F", "F")),  # B < A floor -> RELEASE
        ]
        decs_on = {d.uid: d for d in plan_organization(recs, self.catalog, self.rules)}
        self.assertEqual(decs_on["FOD_A"].action, "KEEP")
        self.assertTrue(any("稀有 RARE_C(C)" in r for r in decs_on["FOD_A"].reasons))
        self.assertEqual(decs_on["FOD_B"].action, "RELEASE")

        # When cover_rare_variant_training=False, FOD_A does not beat N_BEST(S) -> RELEASE
        rules_off = copy.deepcopy(self.rules)
        rules_off["strategy"]["cover_rare_variant_training"] = False
        decs_off = {d.uid: d for d in plan_organization(recs, self.catalog, rules_off)}
        self.assertEqual(decs_off["FOD_A"].action, "RELEASE")

    def test_exclude_special_from_anchor(self) -> None:
        # Special Kibo (特殊奇波) has highest score (9500), normal Kibos have 6000 & 4000.
        recs = [
            make_kibo("SPEC",   500023, "苗鸡", 9500, ("S", "S", "S", "S", "S", "S"),
                      is_deployed=True, deploy_status="特殊奇波"),
            make_kibo("N_BEST", 500023, "苗鸡", 6000, ("B", "B", "B", "B", "B", "B")),
            make_kibo("N_WEAK", 500023, "苗鸡", 4000, ("D", "D", "D", "D", "D", "D")),
        ]
        # Default exclude_special_from_anchor=True -> SPEC stays DEPLOYED, N_BEST becomes BEST!
        decs_on = {d.uid: d for d in plan_organization(recs, self.catalog, self.rules)}
        self.assertEqual(decs_on["SPEC"].action, "KEEP")
        self.assertEqual(decs_on["SPEC"].category, "DEPLOYED")
        self.assertEqual(decs_on["N_BEST"].action, "KEEP")
        self.assertEqual(decs_on["N_BEST"].category, "BEST")
        self.assertEqual(decs_on["N_WEAK"].action, "RELEASE")

        # When exclude_special_from_anchor=False -> SPEC steals BEST and N_BEST is released
        rules_off = copy.deepcopy(self.rules)
        rules_off["strategy"]["exclude_special_from_anchor"] = False
        decs_off = {d.uid: d for d in plan_organization(recs, self.catalog, rules_off)}
        self.assertEqual(decs_off["SPEC"].anchor_uid, "SPEC")
        self.assertEqual(decs_off["N_BEST"].action, "RELEASE")

    def test_fodder_only_highest_tier_toggle(self) -> None:
        recs = [
            make_kibo("BEST",  500005, "火灵仔", 7000, ("D", "C", "D", "D", "D", "SSS")),
            make_kibo("ATK_S", 500005, "火灵仔", 5000, ("F", "S", "F", "F", "F", "F")),
            make_kibo("ATK_A", 500005, "火灵仔", 5200, ("F", "A", "F", "F", "F", "F")),
        ]
        # Default (false): ATK_A fills Top-3 slot #2 -> KEEP
        decs_false = {d.uid: d for d in plan_organization(recs, self.catalog, self.rules)}
        self.assertEqual(decs_false["ATK_S"].action, "KEEP")
        self.assertEqual(decs_false["ATK_A"].action, "KEEP")

        # Plan 1 toggle (true): only S tier kept -> ATK_A RELEASE
        rules_true = copy.deepcopy(self.rules)
        rules_true["strategy"]["fodder_only_highest_tier"] = True
        decs_true = {d.uid: d for d in plan_organization(recs, self.catalog, rules_true)}
        self.assertEqual(decs_true["ATK_S"].action, "KEEP")
        self.assertEqual(decs_true["ATK_A"].action, "RELEASE")

    def test_non_recommended_disabled_plan4(self) -> None:
        rules_p4 = copy.deepcopy(self.rules)
        rules_p4["strategy"]["non_recommended_fodder_min_grade"] = "NONE"
        recs = [
            make_kibo("BEST",     500005, "火灵仔", 7000, ("D", "C", "D", "D", "D", "D")),
            make_kibo("HP_SSS",   500005, "火灵仔", 5000, ("SSS", "F", "F", "F", "F", "F")),  # non-rec -> RELEASE
            make_kibo("ATK_A",    500005, "火灵仔", 4800, ("F", "A", "F", "F", "F", "F")),    # rec >= A -> KEEP
        ]
        decs = {d.uid: d for d in plan_organization(recs, self.catalog, rules_p4)}
        self.assertEqual(decs["ATK_A"].action, "KEEP")
        self.assertEqual(decs["HP_SSS"].action, "RELEASE")
        self.assertTrue(any("非推荐已关闭" in r for r in decs["HP_SSS"].reasons))

    def test_egg_pool_6tier_lines_all_whitelisted(self) -> None:
        # 曦光之蛋 / 闪耀的奇波蛋 6大蛋池限定：雪球线 & 鹰嘴兽线 must also be WHITELIST protected even if weak/unlocked
        recs = [
            make_kibo("XQ_1", 500079, "雪球",   7000, ("S", "S", "S", "S", "S", "S"), rare_tier=6),
            make_kibo("XQ_2", 500079, "雪球",   3000, ("F", "F", "F", "F", "F", "F"), rare_tier=6),
            make_kibo("SB_2", 500081, "碎冰兔", 3000, ("F", "F", "F", "F", "F", "F"), rare_tier=6),
            make_kibo("YZ_1", 500054, "鹰嘴兽", 7000, ("S", "S", "S", "S", "S", "S"), rare_tier=6),
            make_kibo("YZ_2", 500054, "鹰嘴兽", 3000, ("F", "F", "F", "F", "F", "F"), rare_tier=6),
            make_kibo("SJ_2", 500056, "风翼狮鹫", 3000, ("F", "F", "F", "F", "F", "F"), rare_tier=6),
        ]
        decs = {d.uid: d for d in plan_organization(recs, self.catalog, self.rules)}
        for uid in ("XQ_1", "XQ_2", "SB_2", "YZ_1", "YZ_2", "SJ_2"):
            self.assertEqual(decs[uid].action, "KEEP", f"{uid} must be KEEP (egg-pool whitelist)")
            self.assertEqual(decs[uid].category, "WHITELIST")

    def test_recommended_first_anchor_and_fodder_ranking(self) -> None:
        # 1) Dual recommended dims: 500001 迅狼 recommended_dims = ['crit', 'atk'] (indices 4, 1)
        # Low-score S+B (sum=12) MUST beat high-score C+B (sum=9)!
        # And on equal sum=12, peak S+B beats balanced A+A, while A+A is still kept as ATK fodder!
        recs_dual = [
            make_kibo("HIGH_SCORE_WEAK_REC", 500001, "迅狼", 8500, ("S", "B", "S", "S", "C", "S")),
            make_kibo("REC_S_B",             500001, "迅狼", 4800, ("D", "B", "D", "D", "S", "D")),
            make_kibo("REC_A_A",             500001, "迅狼", 5200, ("D", "A", "D", "D", "A", "D")),
            make_kibo("REC_C_C",             500001, "迅狼", 6000, ("C", "C", "C", "C", "C", "C")),
        ]
        decs = {d.uid: d for d in plan_organization(recs_dual, self.catalog, self.rules)}
        self.assertEqual(decs["REC_S_B"].category, "BEST")
        self.assertEqual(decs["REC_S_B"].action, "KEEP")
        self.assertIn("推荐", decs["REC_S_B"].reasons[0])
        self.assertEqual(decs["REC_A_A"].action, "KEEP")
        self.assertEqual(decs["REC_A_A"].category, "FODDER_TOP3")
        self.assertEqual(decs["REC_C_C"].action, "RELEASE")

        # 2) Equal recommended stats -> tie-break by total_score (captures gold/purple traits)
        # 500002 水灵仔 recommended_dims = ['hp'] (index 0)
        recs_tie = [
            make_kibo("HP_S_LOW_SCORE",  500002, "水灵仔", 5200, ("S", "C", "C", "C", "C", "B")),
            make_kibo("HP_S_HIGH_SCORE", 500002, "水灵仔", 7800, ("S", "C", "C", "C", "C", "C")),
            make_kibo("HP_B_HIGH_SCORE", 500002, "水灵仔", 9000, ("B", "A", "A", "A", "A", "A")),
        ]
        decs_tie = {d.uid: d for d in plan_organization(recs_tie, self.catalog, self.rules)}
        self.assertEqual(decs_tie["HP_S_HIGH_SCORE"].category, "BEST")
        self.assertEqual(decs_tie["HP_S_LOW_SCORE"].action, "RELEASE")
        self.assertEqual(decs_tie["HP_B_HIGH_SCORE"].action, "RELEASE")

        # 3) Fodder tie-breaking under recommended_first prefers higher other recommended stat
        # 500005 火灵仔 recommended_dims = ['overlimit', 'atk'] (indices 5, 1)
        recs_fod = [
            make_kibo("ANCHOR", 500005, "火灵仔", 8000, ("B", "C", "B", "B", "B", "SSS")),
            make_kibo("F1_REC_HIGH", 500005, "火灵仔", 4000, ("F", "A", "F", "F", "F", "S")),
            make_kibo("F2_REC_HIGH", 500005, "火灵仔", 4100, ("F", "A", "F", "F", "F", "A")),
            make_kibo("F3_REC_MID",  500005, "火灵仔", 4200, ("F", "A", "F", "F", "F", "B")),
            make_kibo("F4_REC_LOW",  500005, "火灵仔", 7500, ("A", "A", "A", "A", "A", "F")),  # higher score, worst rec
        ]
        decs_fod = {d.uid: d for d in plan_organization(recs_fod, self.catalog, self.rules)}
        for uid in ("ANCHOR", "F1_REC_HIGH", "F2_REC_HIGH", "F3_REC_MID"):
            self.assertEqual(decs_fod[uid].action, "KEEP", f"{uid} should KEEP")
        self.assertEqual(decs_fod["F4_REC_LOW"].action, "RELEASE")

        # 4) Explicit legacy best_ranking_mode='total_score' still selects highest total_score
        rules_tot = copy.deepcopy(self.rules)
        rules_tot["strategy"]["best_ranking_mode"] = "total_score"
        decs_tot = {d.uid: d for d in plan_organization(recs_dual, self.catalog, rules_tot)}
        self.assertEqual(decs_tot["HIGH_SCORE_WEAK_REC"].category, "BEST")

    def test_merge_growth_stages_cross_stage_ranking_and_per_stage_min_one(self) -> None:
        # 500005 火灵仔 (stage 1), 500006 火灵偶 (stage 2), 500007 焰灵偶 (stage 3) — all evo_group_id=20
        # Recommended dims = ['overlimit', 'atk'] (indices 5, 1)
        recs = [
            # Stage 3 wins family BEST with (overlimit=S, atk=S)
            make_kibo("S3_BEST",   500007, "焰灵偶", 8200, ("B", "S", "B", "B", "B", "S"), stage=3),
            make_kibo("S3_WEAK",   500007, "焰灵偶", 6000, ("C", "B", "C", "C", "C", "C"), stage=3),
            # Stage 1 has NO permanent keeper -> best Stage 1 (B/C) kept as STAGE_KEEP, weak released;
            # plus 2x atk=SS fodders competing in the SHARED family pool
            make_kibo("S1_STAGE1", 500005, "火灵仔", 4800, ("D", "B", "D", "D", "D", "B"), stage=1),
            make_kibo("S1_WEAK",   500005, "火灵仔", 3500, ("D", "D", "D", "D", "D", "D"), stage=1),
            make_kibo("S1_FOD_1",  500005, "火灵仔", 5000, ("F", "SSS", "F", "F", "F", "F"), stage=1),
            make_kibo("S1_FOD_2",  500005, "火灵仔", 4900, ("F", "SS",  "F", "F", "F", "F"), stage=1),
            # Stage 2 has a shiny RARE (already satisfies >=1 for Stage 2!) + 2x atk=SS fodders
            # (total 4 atk fodders across Stage 1+2 -> only Top-3 kept across the whole family!)
            make_kibo("S2_SHINY",  500006, "火灵偶", 5100, ("D", "S",  "D", "D", "D", "S"), stage=2, is_shiny=True),
            make_kibo("S2_FOD_3",  500006, "火灵偶", 5200, ("F", "SS", "F", "F", "F", "F"), stage=2),
            make_kibo("S2_FOD_4",  500006, "火灵偶", 4100, ("F", "SS", "F", "F", "F", "F"), stage=2),  # 4th -> RELEASE!
            make_kibo("S2_WEAK",   500006, "火灵偶", 4200, ("D", "C",  "D", "D", "D", "C"), stage=2),
        ]
        decs = {d.uid: d for d in plan_organization(recs, self.catalog, self.rules)}

        self.assertEqual(decs["S3_BEST"].category, "BEST")
        self.assertEqual(decs["S3_WEAK"].action, "RELEASE")

        # Stage 1 keeps S1_FOD_1 (SSS, highest rec in stage 1 -> upgraded to STAGE_KEEP + fodder!) or S1_STAGE1
        # Check exact rec_sum: S1_FOD_1 has overlimit=F(1)+atk=SSS(9)=10, S1_STAGE1 has B(5)+B(5)=10,
        # peak (9,1) > (5,5) so S1_FOD_1 is Stage 1's stage_best!
        self.assertEqual(decs["S1_FOD_1"].action, "KEEP")
        self.assertEqual(decs["S1_FOD_1"].category, "STAGE_KEEP")
        self.assertEqual(decs["S1_WEAK"].action, "RELEASE")
        # Shared Top-3 ATK fodder across whole family: S1_FOD_1 (SSS), S2_FOD_3 (SS, 5200), S1_FOD_2 (SS, 4900)
        # 4th ATK fodder S2_FOD_4 (SS, 4100) MUST be released!
        self.assertEqual(decs["S2_FOD_3"].action, "KEEP")
        self.assertEqual(decs["S1_FOD_2"].action, "KEEP")
        self.assertEqual(decs["S2_FOD_4"].action, "RELEASE")
        # Stage 2 already has S2_SHINY (RARE) -> S2_WEAK released!
        self.assertEqual(decs["S2_SHINY"].action, "KEEP")
        self.assertEqual(decs["S2_WEAK"].action, "RELEASE")
        # Verify EVERY owned stage (500005, 500006, 500007) has >= 1 KEEP!
        for spid in (500005, 500006, 500007):
            kept_in_stage = [r for r in recs if r.pet_id == spid and decs[r.uid].action == "KEEP"]
            self.assertGreaterEqual(len(kept_in_stage), 1, f"Stage {spid} must keep at least 1")

        # When lower stage wins family BEST, higher stage still keeps its own best via STAGE_KEEP
        recs_low_wins = [
            make_kibo("S1_GOD",   500005, "火灵仔", 5500, ("B", "SSS", "B", "B", "B", "SSS"), stage=1),
            make_kibo("S3_MID",   500007, "焰灵偶", 7800, ("B", "B",   "B", "B", "B", "B"),   stage=3),
            make_kibo("S3_TRASH", 500007, "焰灵偶", 6500, ("D", "D",   "D", "D", "D", "D"),   stage=3),
        ]
        decs_lw = {d.uid: d for d in plan_organization(recs_low_wins, self.catalog, self.rules)}
        self.assertEqual(decs_lw["S1_GOD"].category, "BEST")
        self.assertEqual(decs_lw["S3_MID"].action, "KEEP")
        self.assertEqual(decs_lw["S3_MID"].category, "STAGE_KEEP")
        self.assertEqual(decs_lw["S3_TRASH"].action, "RELEASE")

        # When merge_growth_stages=False, Stage 2's S2_FOD_4 gets its own per-stage Top-3 quota -> KEEP
        rules_sep = copy.deepcopy(self.rules)
        rules_sep["strategy"]["merge_growth_stages"] = False
        decs_sep = {d.uid: d for d in plan_organization(recs, self.catalog, rules_sep)}
        self.assertEqual(decs_sep["S2_FOD_4"].action, "KEEP")


if __name__ == "__main__":
    unittest.main(verbosity=2)
