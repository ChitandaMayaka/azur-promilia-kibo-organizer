"""Species + growth stage resolution combining Signature Skill + Name OCR.

Why Signature Skill is the primary anchor:
  In Azur Promilia, 212 out of 215 codex Kibos have a globally unique
  signature skill name (and different growth stages have different signature
  skills!). Players can rename Kibos, but CANNOT rename their signature skill.
  Combining Signature Skill + Name OCR makes species & stage identification
  immune to custom renaming and minor OCR typos.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

ORGANIZER_ROOT = Path(__file__).resolve().parents[2]
_LOCAL_PIXEL_ICON_DIR = ORGANIZER_ROOT / "assets" / "pixel_icons"
_PARENT_PIXEL_ICON_DIR = ORGANIZER_ROOT.parent / "web" / "public" / "assets" / "ui" / "icon" / "petpixelicon"
DEFAULT_PIXEL_ICON_DIR = _LOCAL_PIXEL_ICON_DIR if _LOCAL_PIXEL_ICON_DIR.is_dir() else _PARENT_PIXEL_ICON_DIR


# Trailing edit-pencil icon [✎] is often misread by OCR as one of these chars
_PENCIL_NOISE_CHARS = set("乙公吃么区口记已己ZvVL_[]()（）/\\|·.,，。!！?？:： ")
_CHINESE_KEEP_RE = re.compile(r"[^\u4e00-\u9fff·A-Za-z0-9]")


@dataclass
class SpeciesMatch:
    pet_id: int | None
    species_name: str
    stage: int
    rare_tier: int
    evo_group_name: str
    matched_by: str
    confidence: float
    is_renamed: bool
    name_implies_shiny: bool
    name_implies_starcolor: bool


def _clean_ocr_text(text: str) -> str:
    t = _CHINESE_KEEP_RE.sub("", text or "")
    return t.strip()


def _strip_pencil_suffix(text: str) -> list[str]:
    """Generate candidate clean strings with 0 or 1 trailing pencil-noise char removed."""
    cleaned = _clean_ocr_text(text)
    if not cleaned:
        return []
    cands = [cleaned]
    if len(cleaned) >= 3 and cleaned[-1] in _PENCIL_NOISE_CHARS:
        cands.append(cleaned[:-1])
    elif len(cleaned) >= 4:
        # Also allow stripping 1 arbitrary trailing char if OCR mangled [✎] into a rare CJK char
        cands.append(cleaned[:-1])
    return cands


def _extract_variant_prefix(text: str) -> tuple[str, bool, bool]:
    """Detect and strip 异色 / 星彩 prefix (tolerating minor 1-char OCR slip like 韩彩)."""
    if not text:
        return "", False, False
    if text.startswith("异色") and len(text) >= 4:
        return text[2:], True, False
    if text.startswith("星彩") and len(text) >= 4:
        return text[2:], False, True
    # Tolerate 1-char slip on 星彩 (e.g. 韩彩伶牙狼) or 异色 (e.g. 昇色哈加)
    if len(text) >= 4 and text[1] == "彩" and text[0] not in ("森", "七", "多", "幻"):
        return text[2:], False, True
    if len(text) >= 4 and text[1] == "色":
        return text[2:], True, False
    return text, False, False


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    # Combine SequenceMatcher with character Jaccard for short 2-4 char CJK names
    seq = SequenceMatcher(None, a, b).ratio()
    sa, sb = set(a), set(b)
    jacc = len(sa & sb) / max(len(sa | sb), 1)
    return 0.65 * seq + 0.35 * jacc


class SpeciesMatcher:
    def __init__(
        self,
        catalog: dict[str, Any],
        pixel_icon_dir: Path = DEFAULT_PIXEL_ICON_DIR,
    ) -> None:
        self.catalog = catalog
        self.kibos: dict[str, dict[str, Any]] = catalog["kibos"]
        self.name_to_ids: dict[str, list[int]] = catalog["name_to_ids"]
        self.skill_to_ids: dict[str, list[int]] = catalog["skill_to_ids"]
        self._all_names: list[str] = list(self.name_to_ids.keys())
        self._all_skills: list[str] = list(self.skill_to_ids.keys())
        self.pixel_icon_dir = pixel_icon_dir
        self._pixel_cache: dict[int, list[tuple[np.ndarray, np.ndarray]]] = {}

    def _load_pixel_sprites(self, pet_id: int) -> list[tuple[np.ndarray, np.ndarray]]:
        if pet_id in self._pixel_cache:
            return self._pixel_cache[pet_id]
        out: list[tuple[np.ndarray, np.ndarray]] = []
        if self.pixel_icon_dir.is_dir():
            for suffix in ("_1.webp", "_s1_1.webp"):
                fp = self.pixel_icon_dir / f"tex_icon_pet_{pet_id}{suffix}"
                if not fp.exists():
                    continue
                rgba = np.array(Image.open(fp).convert("RGBA"))
                a = rgba[:, :, 3]
                ys, xs = np.where(a > 40)
                if len(ys) == 0:
                    continue
                crop = rgba[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
                bgr = cv2.cvtColor(crop[:, :, :3], cv2.COLOR_RGB2BGR)
                mask = (crop[:, :, 3] > 40).astype(np.uint8) * 255
                out.append((bgr, mask))
        self._pixel_cache[pet_id] = out
        return out

    def _pixel_tiebreak(
        self, candidate_ids: list[int], slot_crop: np.ndarray | None
    ) -> tuple[int | None, float]:
        """Disambiguate tied species/stage candidates using official pixel sprites."""
        if slot_crop is None or slot_crop.size == 0 or len(candidate_ids) < 2:
            return None, 0.0
        sh, sw = slot_crop.shape[:2]
        scores: list[tuple[float, int]] = []
        for pid in candidate_ids:
            sprites = self._load_pixel_sprites(pid)
            best = -1.0
            for bgr, mask in sprites:
                for flip in (False, True):
                    b = cv2.flip(bgr, 1) if flip else bgr
                    m = cv2.flip(mask, 1) if flip else mask
                    denom = max(b.shape[0], b.shape[1], 1)
                    for frac in (0.25, 0.35, 0.45, 0.58, 0.72, 0.85):
                        tw = max(10, int(round(sw * frac * (b.shape[1] / denom))))
                        th = max(10, int(round(sw * frac * (b.shape[0] / denom))))
                        if tw >= sw or th >= sh:
                            continue
                        ts = cv2.resize(b, (tw, th), interpolation=cv2.INTER_AREA)
                        ms = cv2.resize(m, (tw, th), interpolation=cv2.INTER_NEAREST)
                        res = cv2.matchTemplate(slot_crop, ts, cv2.TM_CCOEFF_NORMED, mask=ms)
                        _, mv, _, _ = cv2.minMaxLoc(res)
                        if np.isfinite(mv) and mv > best:
                            best = float(mv)
            scores.append((best, pid))
        scores.sort(reverse=True)
        if len(scores) >= 2 and scores[0][0] >= 0.30 and (scores[0][0] - scores[1][0]) >= 0.08:
            return scores[0][1], scores[0][0]
        return None, 0.0

    def _match_skill(self, raw_skill: str) -> tuple[list[int], float, str]:
        cleaned = _clean_ocr_text(raw_skill)
        if not cleaned:
            return [], 0.0, ""
        if cleaned in self.skill_to_ids:
            return list(self.skill_to_ids[cleaned]), 1.0, cleaned

        scored: list[tuple[float, str]] = []
        for sk in self._all_skills:
            seq = SequenceMatcher(None, cleaned, sk).ratio()
            comb = _similarity(cleaned, sk)
            sc = seq if len(cleaned) == len(sk) and len(sk) >= 3 else comb
            scored.append((sc, sk))
        scored.sort(reverse=True)
        if not scored:
            return [], 0.0, ""

        best_sc, best_sk = scored[0]
        # Collect ALL tied top skills (within 0.02 of best_sc) so we never arbitrarily pick wrong stage!
        tied_skills = [sk for sc, sk in scored if (best_sc - sc) <= 0.02]
        next_non_tied = next((sc for sc, _ in scored if (best_sc - sc) > 0.02), 0.0)

        if best_sc >= 0.72 or (best_sc >= 0.68 and (best_sc - next_non_tied) >= 0.12):
            ids: list[int] = []
            for sk in tied_skills:
                for pid in self.skill_to_ids[sk]:
                    if pid not in ids:
                        ids.append(pid)
            return ids, best_sc, best_sk
        return [], best_sc, best_sk

    def _joint_fallback(self, raw_name: str, raw_skill: str) -> tuple[int | None, float]:
        """Joint (skill + name) scoring across all codex Kibos when rare CJK chars hurt both."""
        c_skill = _clean_ocr_text(raw_skill)
        c_name = _clean_ocr_text(raw_name)
        if not c_skill or not c_name:
            return None, 0.0
        base_name, _, _ = _extract_variant_prefix(c_name)
        scored: list[tuple[float, int]] = []
        for pid_str, rec in self.kibos.items():
            if not rec.get("in_codex"):
                continue
            sigs = rec.get("signature_skills") or []
            if not sigs:
                continue
            best_sk = max(SequenceMatcher(None, c_skill, s).ratio() for s in sigs)
            nm = rec.get("name") or ""
            nm_sc = max(
                SequenceMatcher(None, base_name, nm).ratio(),
                SequenceMatcher(None, c_name, nm).ratio(),
            )
            joint = 0.65 * best_sk + 0.35 * nm_sc
            scored.append((joint, int(pid_str)))
        scored.sort(reverse=True)
        if len(scored) >= 2 and scored[0][0] >= 0.58 and (scored[0][0] - scored[1][0]) >= 0.15:
            return scored[0][1], round(min(0.90, scored[0][0] + 0.12), 4)
        return None, 0.0

    def _match_name(self, raw_name: str) -> tuple[list[int], float, str, bool, bool]:
        best_ids: list[int] = []
        best_score = 0.0
        best_name = ""
        best_shiny = False
        best_star = False

        cands = _strip_pencil_suffix(raw_name)
        for cand in cands:
            base, is_sh, is_st = _extract_variant_prefix(cand)
            # Try both stripped base and raw cand (in case a species name legitimately has '彩' as 2nd char)
            for attempt, sh, st in ((base, is_sh, is_st), (cand, False, False)):
                if not attempt:
                    continue
                if attempt in self.name_to_ids:
                    # Prefer exact match with recognized variant prefix
                    bonus = 0.01 if (sh or st) else 0.0
                    if 1.0 + bonus > best_score:
                        best_ids = list(self.name_to_ids[attempt])
                        best_score = 1.0 + bonus
                        best_name = attempt
                        best_shiny = sh
                        best_star = st
                else:
                    for nm in self._all_names:
                        sc = _similarity(attempt, nm)
                        if sc > best_score:
                            best_score = sc
                            best_ids = list(self.name_to_ids[nm])
                            best_name = nm
                            best_shiny = sh
                            best_star = st

        best_score = min(best_score, 1.0)
        if best_score < 0.65:
            # Still return detected variant prefix if obvious
            _, sh0, st0 = _extract_variant_prefix(_clean_ocr_text(raw_name))
            return [], best_score, "", sh0, st0
        return best_ids, best_score, best_name, best_shiny, best_star

    def match(
        self,
        raw_name: str,
        raw_skill: str,
        slot_crop: np.ndarray | None = None,
    ) -> SpeciesMatch:
        skill_ids, skill_sc, _ = self._match_skill(raw_skill)
        name_ids, name_sc, _, name_shiny, name_star = self._match_name(raw_name)

        chosen_id: int | None = None
        matched_by = "unknown"
        confidence = 0.0
        is_renamed = False

        # Case 1: Both skill and name matched and intersect!
        if skill_ids and name_ids:
            inter = [pid for pid in skill_ids if pid in name_ids]
            if len(inter) == 1:
                chosen_id = inter[0]
                matched_by = "skill+name"
                confidence = min(1.0, 0.55 * skill_sc + 0.45 * name_sc + 0.08)
            elif len(inter) > 1:
                # Duplicate name clones like 苗鸡(500023 vs 500297 sp) -> prefer normal first
                chosen_id = inter[0]
                matched_by = "skill+name"
                confidence = min(1.0, 0.55 * skill_sc + 0.45 * name_sc + 0.08)
            elif len(skill_ids) == 1 and skill_sc >= 0.85:
                chosen_id = skill_ids[0]
                matched_by = "skill"
                confidence = skill_sc * 0.95
                is_renamed = name_sc < 0.70
            elif len(skill_ids) > 1:
                tb_id, tb_sc = self._pixel_tiebreak(skill_ids, slot_crop)
                if tb_id is not None:
                    chosen_id = tb_id
                    matched_by = "skill+pixel"
                    confidence = round(min(0.95, 0.60 * skill_sc + 0.40 * min(1.0, tb_sc * 1.8)), 4)
            elif name_sc >= 0.90:
                chosen_id = name_ids[0]
                matched_by = "name"
                confidence = name_sc * 0.92
        # Case 2: Only skill matched (common if player renamed Kibo or rare CJK char in name!)
        elif skill_ids:
            if len(skill_ids) == 1:
                chosen_id = skill_ids[0]
                matched_by = "skill"
                confidence = skill_sc * 0.95
                is_renamed = bool(_clean_ocr_text(raw_name))
            else:
                # Could be one of the 3 known shared-skill pairs OR a fuzzy skill tie (e.g. 焰哞冲击 vs 焰牛冲击)
                raw_clean = _clean_ocr_text(raw_name)
                if set(skill_ids) == {500057, 500091}:
                    chosen_id = 500091 if "拱" in raw_clean else 500057
                    matched_by = "skill"
                    confidence = skill_sc * 0.88
                    is_renamed = bool(raw_clean)
                elif set(skill_ids) in ({500023, 500297}, {500024, 500298}):
                    chosen_id = skill_ids[0]
                    matched_by = "skill"
                    confidence = skill_sc * 0.88
                    is_renamed = bool(raw_clean)
                else:
                    # Fuzzy tie between distinct species/stages -> MUST break via pixel sprite (never guess!)
                    tb_id, tb_sc = self._pixel_tiebreak(skill_ids, slot_crop)
                    if tb_id is not None:
                        chosen_id = tb_id
                        matched_by = "skill+pixel"
                        confidence = round(min(0.95, 0.60 * skill_sc + 0.40 * min(1.0, tb_sc * 1.8)), 4)
        # Case 3: Only name matched (e.g. if battle tab wasn't visible)
        elif name_ids and name_sc >= 0.72:
            chosen_id = name_ids[0]
            matched_by = "name"
            confidence = name_sc * 0.90
        # Case 4: Joint (skill + name) fallback for rare CJK characters
        else:
            j_id, j_conf = self._joint_fallback(raw_name, raw_skill)
            if j_id is not None:
                chosen_id = j_id
                matched_by = "joint"
                confidence = j_conf

        if chosen_id is None:
            return SpeciesMatch(
                pet_id=None,
                species_name="",
                stage=0,
                rare_tier=0,
                evo_group_name="",
                matched_by="unknown",
                confidence=0.0,
                is_renamed=False,
                name_implies_shiny=name_shiny,
                name_implies_starcolor=name_star,
            )

        rec = self.kibos[str(chosen_id)]
        # Verify whether raw name looks genuinely renamed vs minor 1-char OCR typo
        if matched_by == "skill+name":
            is_renamed = False
        elif matched_by == "skill":
            raw_base, _, _ = _extract_variant_prefix(_clean_ocr_text(raw_name))
            if _similarity(raw_base, rec["name"]) >= 0.50:
                is_renamed = False

        return SpeciesMatch(
            pet_id=chosen_id,
            species_name=rec["name"],
            stage=rec["stage"],
            rare_tier=rec["rare_tier"],
            evo_group_name=rec["evo_group_name"],
            matched_by=matched_by,
            confidence=round(confidence, 4),
            is_renamed=is_renamed,
            name_implies_shiny=name_shiny,
            name_implies_starcolor=name_star,
        )
