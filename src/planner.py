"""Global Kibo organization decision engine (Rules 1, 2, 3 + configurable training fodder).

Pure offline logic — 100% deterministic and unit-testable.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from .models import (
    DecisionItem,
    KiboRecord,
    STAT_DIMS,
    STAT_DIM_NAMES_ZH,
    grade_to_int,
)


def _collect_whitelist(rules: dict[str, Any]) -> tuple[set[str], set[int], set[str]]:
    wl = rules.get("whitelist") or {}
    exclude = {str(x).strip() for x in (wl.get("exclude_names") or []) if str(x).strip()}
    names: set[str] = set()
    for key in ("mythical_names", "char_and_story_names", "uncatchable_egg_names", "custom_names"):
        for item in wl.get(key) or []:
            s = str(item).strip()
            if s and s not in exclude:
                names.add(s)
    pet_ids = {int(x) for x in (wl.get("custom_pet_ids") or []) if str(x).strip().isdigit()}
    return names, pet_ids, exclude


def _parse_min_grade(val: Any) -> int | None:
    """Parse grade threshold config: 'NONE' -> None (disabled), '' -> 0 (no floor), 'A'..'SSS' -> 6..9."""
    if val is None:
        return 0
    s = str(val).strip().upper()
    if not s:
        return 0
    if s in ("NONE", "OFF", "DISABLE", "DISABLED"):
        return None
    return grade_to_int(s)


def _recommended_dims_for(catalog_kibo: dict[str, Any] | None) -> list[str]:
    if not catalog_kibo:
        return []
    dims = catalog_kibo.get("recommended_dims") or []
    return [d for d in dims if d in STAT_DIMS]


def _recommended_dim_grades(rec: KiboRecord, catalog_kibo: dict[str, Any] | None) -> list[int]:
    return [rec.stats[dim].grade_num for dim in _recommended_dims_for(catalog_kibo) if dim in rec.stats]


def _recommended_dim_sum(rec: KiboRecord, catalog_kibo: dict[str, Any] | None) -> int:
    return sum(_recommended_dim_grades(rec, catalog_kibo))


def _grade_histogram(rec: KiboRecord) -> tuple[int, ...]:
    vec = rec.grade_vector()
    return tuple(sum(1 for g in vec if g == lvl) for lvl in range(9, 0, -1))


def _anchor_sort_key(
    rec: KiboRecord,
    catalog_kibo: dict[str, Any] | None,
    mode: str,
) -> tuple[Any, ...]:
    rec_grades = _recommended_dim_grades(rec, catalog_kibo)
    rec_sum = sum(rec_grades)
    rec_sorted_desc = tuple(sorted(rec_grades, reverse=True))
    rec_tuple = tuple(rec_grades)
    hist = _grade_histogram(rec)
    if mode == "six_dim_sum":
        return (
            rec.six_dim_sum,
            rec.total_score,
            rec_sum,
            rec_sorted_desc,
            hist,
            int(rec.is_locked),
            rec.level,
            rec_tuple,
        )
    if mode == "total_score":
        return (
            rec.total_score,
            rec.six_dim_sum,
            rec_sum,
            rec_sorted_desc,
            hist,
            int(rec.is_locked),
            rec.level,
            rec_tuple,
        )
    # Default: recommended_first — compare recommended stats first, then peak tier,
    # then total_score (captures gold/purple innate traits when recommended stats tie).
    return (
        rec_sum,
        rec_sorted_desc,
        rec.total_score,
        rec.six_dim_sum,
        hist,
        int(rec.is_locked),
        rec.level,
        rec_tuple,
    )


def plan_organization(
    records: list[KiboRecord],
    catalog: dict[str, Any],
    rules: dict[str, Any],
    manual_overrides: dict[str, str] | None = None,
) -> list[DecisionItem]:
    """Compute KEEP / RELEASE / REVIEW decisions for all scanned Kibos.

    Optional `manual_overrides` maps `uid -> 'KEEP' | 'RELEASE'`:
      - 'KEEP' is always allowed (lets the user protect any Kibo on the fly).
      - 'RELEASE' is ONLY allowed on non-hard-protected, non-review Kibos
        (never overrides Rule 1 rare / whitelist / deployed / locked / review).
    """
    strategy = rules.get("strategy") or {}

    # Backward-compatible legacy train_fodder_top_k fallback
    legacy_k = int(strategy.get("train_fodder_top_k", 3))
    rec_top_k = max(0, int(strategy.get("recommended_fodder_top_k", legacy_k)))
    nonrec_top_k = max(0, int(strategy.get("non_recommended_fodder_top_k", min(legacy_k, 2))))

    rec_min_raw = strategy.get("recommended_fodder_min_grade", "A")
    nonrec_min_raw = strategy.get("non_recommended_fodder_min_grade", "S")
    rec_min_g = _parse_min_grade(rec_min_raw)
    nonrec_min_g = _parse_min_grade(nonrec_min_raw)

    only_highest_tier = bool(strategy.get("fodder_only_highest_tier", False))
    cover_rare_training = bool(strategy.get("cover_rare_variant_training", True))
    exclude_special_anchor = bool(strategy.get("exclude_special_from_anchor", True))
    merge_growth_stages = bool(strategy.get("merge_growth_stages", True))

    ranking_mode = str(strategy.get("best_ranking_mode", "recommended_first"))
    rare_as_anchor = bool(strategy.get("rare_participates_as_anchor", True))
    rare_counts_fodder = bool(strategy.get("rare_counts_toward_fodder_quota", False))
    auto_lock = bool(strategy.get("auto_lock_kept_kibos", False))
    min_rare_tier = int(strategy.get("protect_min_rare_tier", 8))
    min_sp_conf = float(strategy.get("min_species_confidence", 0.55))
    skip_boxes = {str(x).strip().zfill(2) for x in (strategy.get("skip_release_boxes") or []) if str(x).strip()}

    wl_names, wl_ids, exclude_names = _collect_whitelist(rules)
    kibo_meta: dict[str, dict[str, Any]] = catalog.get("kibos") or {}

    # Guard against duplicate UIDs (never allow silent overwrites!)
    seen_uids: set[str] = set()
    for r in records:
        if r.uid in seen_uids:
            raise ValueError(f"检测到重复的奇波 UID: {r.uid}（可能是箱号冲突导致），请重新扫描！")
        seen_uids.add(r.uid)

    # Working state per uid
    decisions: dict[str, DecisionItem] = {}
    hard_protected: set[str] = set()
    whitelist_uids: set[str] = set()
    review_uids: set[str] = set()

    # ---- Pass 1: Fail-Safe & Rule 1 absolute protection ----
    for r in records:
        meta = kibo_meta.get(str(r.pet_id)) if r.pet_id is not None else None
        reasons: list[str] = []
        category = ""
        must_lock_on_keep = False

        # 1a. Rare variant checks (闪光 / 异色 / 星彩 / 未知稀有徽章) — even if unlocked or low OCR conf!
        if r.is_shiny:
            reasons.append("稀有保护：异色奇波")
        if r.is_starcolor:
            reasons.append("稀有保护：星彩奇波")
        if r.is_flash:
            reasons.append("稀有保护：闪光奇波")
        if r.has_unknown_rare_badge:
            reasons.append("稀有保护：检测到稀有徽章")
        if reasons:
            category = "RARE"
            must_lock_on_keep = True

        # 1b. Mythical / uncatchable / editable whitelist check
        in_whitelist = False
        if r.pet_id is not None:
            if r.pet_id in wl_ids:
                in_whitelist = True
                reasons.append("白名单保护：自定义ID白名单")
            elif r.species_name in wl_names:
                in_whitelist = True
                reasons.append("白名单保护：幻兽/不可大世界星结白名单")
            elif r.rare_tier >= min_rare_tier and r.species_name not in exclude_names:
                in_whitelist = True
                reasons.append(f"稀有阶别保护：阶别{r.rare_tier}（幻兽/高阶）")
            elif meta and (not meta.get("is_catchable", True)) and r.species_name not in exclude_names:
                in_whitelist = True
                reasons.append("白名单保护：不可大世界捕捉")
        if in_whitelist:
            whitelist_uids.add(r.uid)
            if not category:
                category = "WHITELIST"
            must_lock_on_keep = True

        # 1c. Parse failure / low confidence -> REVIEW (never release!)
        parse_ok = (
            r.pet_id is not None
            and r.species_confidence >= min_sp_conf
            and r.stats_valid
            and r.total_score > 0
        )
        if not parse_ok and not reasons:
            review_reasons = list(r.parse_warnings) or ["识别置信度不足，保守不放生"]
            review_uids.add(r.uid)
            decisions[r.uid] = DecisionItem(
                uid=r.uid,
                action="REVIEW",
                need_lock=False,
                category="REVIEW",
                reasons=review_reasons,
            )
            continue
        elif not parse_ok and reasons:
            reasons.append("部分属性识别存疑（已按稀有/白名单强制保护）")

        # 1d. Deployed / working / riding / special in-game (cannot be selected for release)
        if r.is_deployed:
            st_lbl = r.deploy_status or "家园/出战中"
            reasons.append(f"{st_lbl}（游戏内不可选放生）")
            if not category:
                category = "DEPLOYED"

        # 1e. Already locked by player
        if r.is_locked:
            reasons.append("玩家已上锁")
            if not category:
                category = "LOCKED"

        # 1f. Excluded box
        if r.box_num and r.box_num.zfill(2) in skip_boxes:
            reasons.append(f"位于跳过放生箱({r.box_label or r.box_num})")
            if not category:
                category = "SKIP_BOX"

        if reasons:
            hard_protected.add(r.uid)
            decisions[r.uid] = DecisionItem(
                uid=r.uid,
                action="KEEP",
                need_lock=bool(auto_lock and must_lock_on_keep and not r.is_locked),
                category=category,
                reasons=reasons,
            )

    # ---- Pass 2: Group by evolution family (normal catchable Kibos) or pet_id ----
    # Whitelist (mythical / egg-only / char & story / custom) and special Kibos remain isolated
    # per pet_id; regular Kibos merge growth stages by evo_group_id while guaranteeing >=1 per stage.
    groups: dict[tuple[str, int], list[KiboRecord]] = defaultdict(list)
    for r in records:
        if r.pet_id is None or r.uid in review_uids:
            continue
        rmeta = kibo_meta.get(str(r.pet_id)) or {}
        is_special_kibo = (
            r.deploy_status == "特殊奇波"
            or bool(rmeta.get("is_special"))
            or bool(rmeta.get("is_char_kibo"))
        )
        is_excluded_from_evo = (r.uid in whitelist_uids) or (exclude_special_anchor and is_special_kibo)
        eg_id = int(rmeta.get("evo_group_id") or 0)
        if merge_growth_stages and (not is_excluded_from_evo) and eg_id > 0:
            gkey = ("evo", eg_id)
        else:
            gkey = ("pet", int(r.pet_id))
        groups[gkey].append(r)

    for gkey, members in groups.items():
        valid_members = [m for m in members if m.stats_valid and m.total_score > 0]
        if not valid_members:
            continue

        is_merged_evo = (gkey[0] == "evo") and (len({m.pet_id for m in members}) > 1)

        # 2a. Select Best Aptitude Anchor B* (with optional Special-Kibo & Rare isolation)
        anchor_pool = list(valid_members)
        if exclude_special_anchor:
            non_special = [m for m in anchor_pool if m.deploy_status != "特殊奇波"]
            if non_special:
                anchor_pool = non_special
        if not rare_as_anchor:
            non_rare = [m for m in anchor_pool if not m.is_rare_variant]
            if non_rare:
                anchor_pool = non_rare

        best = max(
            anchor_pool,
            key=lambda m: _anchor_sort_key(m, kibo_meta.get(str(m.pet_id)), ranking_mode),
        )
        best_meta = kibo_meta.get(str(best.pet_id))
        rdims_ordered = _recommended_dims_for(best_meta)
        rec_dims = set(rdims_ordered)
        best_rec_txt = "/".join(
            f"{STAT_DIM_NAMES_ZH[d]}{best.stats[d].grade}" for d in rdims_ordered if d in best.stats
        )
        evo_name = str((best_meta or {}).get("evo_group_name") or best.species_name)
        scope_lbl = f"同系({evo_name})" if is_merged_evo else "同种"
        best_id_lbl = f"{best.species_name} {best.uid}" if is_merged_evo else best.uid

        if ranking_mode == "recommended_first" and best_rec_txt:
            best_reason = f"{scope_lbl}推荐资质最佳（推荐 {best_rec_txt}，总评 {best.total_score}，六维 {best.grade_summary()}）"
            best_ref_brief = f"{best_id_lbl}（推荐 {best_rec_txt}，总评 {best.total_score}，{best.grade_summary()}）"
        elif ranking_mode == "six_dim_sum":
            best_reason = f"{scope_lbl}六维最佳（六维和 {best.six_dim_sum}，总评 {best.total_score}，六维 {best.grade_summary()}）"
            best_ref_brief = f"{best_id_lbl}（六维和 {best.six_dim_sum}，总评 {best.total_score}，{best.grade_summary()}）"
        else:
            best_reason = f"{scope_lbl}资质最佳（总评 {best.total_score}，六维 {best.grade_summary()}）"
            best_ref_brief = f"{best_id_lbl}（总评 {best.total_score}，{best.grade_summary()}）"

        # Mark B* as KEEP
        if best.uid in decisions:
            dec = decisions[best.uid]
            dec.reasons.append(best_reason)
            dec.anchor_uid = best.uid
            if auto_lock and not best.is_locked:
                dec.need_lock = True
        else:
            decisions[best.uid] = DecisionItem(
                uid=best.uid,
                action="KEEP",
                need_lock=bool(auto_lock and not best.is_locked),
                category="BEST",
                reasons=[best_reason],
                anchor_uid=best.uid,
            )

        # 2b. Build training target set: B* + (optionally) all Rare variants in this group
        training_targets: list[KiboRecord] = [best]
        if cover_rare_training:
            for m in valid_members:
                if m.is_rare_variant and m.uid != best.uid:
                    training_targets.append(m)

        # Precompute per-dim policy (min_grade, top_k, lowest_target, is_rec)
        dim_policy: dict[str, tuple[int | None, int, KiboRecord, bool]] = {}
        for dim in STAT_DIMS:
            is_rec = (dim in rec_dims) or (len(rec_dims) == 0)
            d_min = rec_min_g if is_rec else nonrec_min_g
            d_k = rec_top_k if is_rec else nonrec_top_k
            # Lowest target on this dim (prefer `best` on ties for cleaner reasons)
            lowest_t = min(
                training_targets,
                key=lambda t: (t.stats[dim].grade_num, 0 if t.uid == best.uid else 1),
            )
            dim_policy[dim] = (d_min, d_k, lowest_t, is_rec)

        # Track both raw beaten dims (any dim > target) and eligible dims (also >= min_grade floor)
        raw_beaten_by_uid: dict[str, list[str]] = defaultdict(list)
        eligible_dims_by_uid: dict[str, list[str]] = defaultdict(list)
        for x in valid_members:
            if x.uid == best.uid:
                continue
            for dim in STAT_DIMS:
                d_min, d_k, lowest_t, _ = dim_policy[dim]
                xg = x.stats[dim].grade_num
                if xg > lowest_t.stats[dim].grade_num:
                    raw_beaten_by_uid[x.uid].append(dim)
                    if d_min is not None and d_k > 0 and xg >= d_min:
                        eligible_dims_by_uid[x.uid].append(dim)

        # 2c. Select potential training fodder per dimension (shared across merged growth stages)
        # uid -> list[(dim, rank_1, dim_k, is_rec, target_ref)]
        fodder_hits: dict[str, list[tuple[str, int, int, bool, KiboRecord]]] = defaultdict(list)
        for dim in STAT_DIMS:
            d_min, d_k, lowest_t, is_rec = dim_policy[dim]
            if d_min is None or d_k <= 0:
                continue

            cands: list[KiboRecord] = []
            for x in valid_members:
                if x.uid == best.uid:
                    continue
                if (not rare_counts_fodder) and (x.is_rare_variant or x.is_deployed):
                    continue
                xg = x.stats[dim].grade_num
                if xg > lowest_t.stats[dim].grade_num and xg >= d_min:
                    cands.append(x)

            if not cands:
                continue

            if only_highest_tier:
                max_g = max(c.stats[dim].grade_num for c in cands)
                cands = [c for c in cands if c.stats[dim].grade_num == max_g]

            def _fodder_sort_key(x: KiboRecord) -> tuple[Any, ...]:
                elig_dims = eligible_dims_by_uid[x.uid]
                if ranking_mode == "recommended_first":
                    rec_elig_cnt = sum(1 for d in elig_dims if d in rec_dims)
                    rg = _recommended_dim_grades(x, kibo_meta.get(str(x.pet_id)))
                    return (
                        x.stats[dim].grade_num,
                        rec_elig_cnt,
                        len(elig_dims),
                        sum(rg),
                        tuple(sorted(rg, reverse=True)),
                        x.total_score,
                        x.six_dim_sum,
                        int(x.is_locked),
                    )
                return (
                    x.stats[dim].grade_num,
                    len(elig_dims),
                    x.total_score,
                    x.six_dim_sum,
                    int(x.is_locked),
                )

            cands.sort(key=_fodder_sort_key, reverse=True)
            for rank_1, cand in enumerate(cands[:d_k], start=1):
                # Prefer citing `best` if cand beats `best`; otherwise cite the rare variant it helps
                ref_t = best if cand.stats[dim].grade_num > best.stats[dim].grade_num else lowest_t
                fodder_hits[cand.uid].append((dim, rank_1, d_k, is_rec, ref_t))

        # 2d. Per-stage minimum-1 guarantee when growth stages are merged:
        # Every distinct growth stage (pet_id) owned must retain at least 1 permanent keeper.
        stage_keepers: dict[str, KiboRecord] = {}
        if gkey[0] == "evo":
            by_stage: dict[int, list[KiboRecord]] = defaultdict(list)
            for m in members:
                if m.pet_id is not None:
                    by_stage[int(m.pet_id)].append(m)
            for spid, stage_members in by_stage.items():
                has_perm_keeper = any(
                    (m.uid == best.uid) or (m.uid in hard_protected) for m in stage_members
                )
                if has_perm_keeper:
                    continue
                stage_valid = [m for m in stage_members if m.stats_valid and m.total_score > 0]
                if not stage_valid:
                    continue
                sb = max(
                    stage_valid,
                    key=lambda m: _anchor_sort_key(m, kibo_meta.get(str(m.pet_id)), ranking_mode),
                )
                stage_keepers[sb.uid] = sb

        # 2e. Apply stage-keeper / fodder decisions and RELEASE remaining non-protected members
        for x in members:
            if x.uid == best.uid:
                continue

            is_stage_keeper = x.uid in stage_keepers
            hits = fodder_hits.get(x.uid, [])
            hit_reasons: list[str] = []
            hit_dims: list[str] = []
            for d, rk, dk, is_rec, ref_t in hits:
                hit_dims.append(d)
                tag = "推荐属性" if (is_rec and rec_dims) else ("非推荐属性" if rec_dims else "六维")
                if ref_t.uid == best.uid:
                    b_lbl = f"{best.species_name} " if (is_merged_evo and best.pet_id != x.pet_id) else ""
                    tgt_desc = f"最佳 {b_lbl}{best.stats[d].grade}"
                else:
                    r_lbl = f"{ref_t.species_name} " if (is_merged_evo and ref_t.pet_id != x.pet_id) else ""
                    tgt_desc = f"稀有 {r_lbl}{ref_t.uid}({ref_t.stats[d].grade})"
                hit_reasons.append(
                    f"潜能训练[{tag} Top-{dk}]：{STAT_DIM_NAMES_ZH[d]} {x.stats[d].grade} > {tgt_desc}（第{rk}/{dk}名）"
                )

            if is_stage_keeper:
                x_meta = kibo_meta.get(str(x.pet_id))
                x_rdims = _recommended_dims_for(x_meta)
                x_rec_txt = "/".join(
                    f"{STAT_DIM_NAMES_ZH[d]}{x.stats[d].grade}" for d in x_rdims if d in x.stats
                )
                rec_part = f"推荐 {x_rec_txt}，" if (ranking_mode == "recommended_first" and x_rec_txt) else ""
                stage_reason = (
                    f"阶段保底保留：{x.species_name}阶段最佳（{rec_part}总评 {x.total_score}，"
                    f"六维 {x.grade_summary()}；全系最佳：{best.species_name} {best.uid}）"
                )
                all_reasons = [stage_reason, *hit_reasons]
                if x.uid in decisions:
                    dec = decisions[x.uid]
                    dec.reasons.extend(all_reasons)
                    dec.anchor_uid = best.uid
                    dec.beaten_dims = sorted(set(dec.beaten_dims) | set(hit_dims))
                    if auto_lock and not x.is_locked:
                        dec.need_lock = True
                else:
                    decisions[x.uid] = DecisionItem(
                        uid=x.uid,
                        action="KEEP",
                        need_lock=bool(auto_lock and not x.is_locked),
                        category="STAGE_KEEP",
                        reasons=all_reasons,
                        anchor_uid=best.uid,
                        beaten_dims=hit_dims,
                    )
            elif hits:
                if x.uid in decisions:
                    dec = decisions[x.uid]
                    dec.reasons.extend(hit_reasons)
                    dec.anchor_uid = best.uid
                    dec.beaten_dims = sorted(set(dec.beaten_dims) | set(hit_dims))
                    if auto_lock and not x.is_locked:
                        dec.need_lock = True
                else:
                    decisions[x.uid] = DecisionItem(
                        uid=x.uid,
                        action="KEEP",
                        need_lock=bool(auto_lock and not x.is_locked),
                        category="FODDER_TOP3",
                        reasons=hit_reasons,
                        anchor_uid=best.uid,
                        beaten_dims=hit_dims,
                    )
            elif x.uid in decisions:
                decisions[x.uid].anchor_uid = best.uid
            else:
                raw_beaten = raw_beaten_by_uid.get(x.uid, [])
                elig = eligible_dims_by_uid.get(x.uid, [])
                if elig:
                    e_txt = "、".join(f"{STAT_DIM_NAMES_ZH[d]}({x.stats[d].grade})" for d in elig)
                    tier_note = "或低于最高梯队" if only_highest_tier else ""
                    rel_reason = (
                        f"虽有达标维度（{e_txt}），但未进入该维陪练名额{tier_note}；"
                        f"基准：{best_ref_brief}"
                    )
                elif raw_beaten:
                    b_txt = "、".join(
                        f"{STAT_DIM_NAMES_ZH[d]}({x.stats[d].grade})" for d in raw_beaten
                    )
                    rec_lbl = "已关闭" if rec_min_g is None else (f"≥{str(rec_min_raw).strip().upper()}" if rec_min_g > 0 else "不限")
                    nonrec_lbl = "已关闭" if nonrec_min_g is None else (f"≥{str(nonrec_min_raw).strip().upper()}" if nonrec_min_g > 0 else "不限")
                    rel_reason = (
                        f"虽有维度高于目标（{b_txt}），但未达潜能训练最低评级门槛"
                        f"（推荐{rec_lbl} / 非推荐{nonrec_lbl}）；"
                        f"基准：{best_ref_brief}"
                    )
                else:
                    rel_reason = f"六维均不高于目标奇波 {best_ref_brief}"
                decisions[x.uid] = DecisionItem(
                    uid=x.uid,
                    action="RELEASE",
                    need_lock=False,
                    category="RELEASE",
                    reasons=[rel_reason],
                    anchor_uid=best.uid,
                    beaten_dims=raw_beaten,
                )

    # ---- Pass 3: Apply per-run manual overrides (strictly respecting Rule 1 safety) ----
    if manual_overrides:
        rec_map = {r.uid: r for r in records}
        for uid, raw_act in manual_overrides.items():
            if uid not in decisions:
                continue
            ov_act = str(raw_act).strip().upper()
            dec = decisions[uid]
            rec = rec_map[uid]
            if ov_act == "KEEP" and dec.action != "KEEP":
                dec.action = "KEEP"
                dec.category = "MANUAL_KEEP"
                dec.need_lock = bool(auto_lock and not rec.is_locked)
                dec.reasons = ["用户手动指定保留（覆盖默认规则）"] + list(dec.reasons)
            elif ov_act == "RELEASE" and dec.action != "RELEASE":
                # Hard safety invariant: NEVER force-release Rule 1 protected or REVIEW Kibos!
                if (
                    uid in hard_protected
                    or uid in review_uids
                    or rec.is_rare_variant
                    or rec.is_locked
                    or rec.is_deployed
                ):
                    continue
                dec.action = "RELEASE"
                dec.category = "MANUAL_RELEASE"
                dec.need_lock = False
                dec.reasons = ["用户手动指定放生（覆盖默认规则）"] + list(dec.reasons)

    return [decisions[r.uid] for r in records]
