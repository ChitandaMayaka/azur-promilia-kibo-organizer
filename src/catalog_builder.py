"""Build Kibo catalog & default editable whitelist from unpacked kibo_data/tables."""

from __future__ import annotations

import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
ORGANIZER_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TABLES_DIR = REPO_ROOT / "kibo_data" / "tables"
DEFAULT_COMPENDIUM = REPO_ROOT / "kibo_data" / "kibo_compendium.json"
DEFAULT_CATALOG_OUT = ORGANIZER_ROOT / "data" / "kibo_catalog.json"
DEFAULT_RULES_OUT = ORGANIZER_ROOT / "config" / "protected_rules.yaml"


# Map pet.json attrRecommend enum IDs (matching pet_learningenum.json) -> STAT_DIMS keys
_ATTR_ENUM_TO_DIM: dict[str, str] = {
    "5": "hp",
    "1": "atk",
    "3": "def",
    "230": "brk",
    "7": "crit",
    "229": "overlimit",
}


def _load_json(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def build_catalog(
    compendium_path: Path = DEFAULT_COMPENDIUM,
    tables_dir: Path = DEFAULT_TABLES_DIR,
    out_path: Path = DEFAULT_CATALOG_OUT,
) -> dict[str, Any]:
    """Generate a compact lookup catalog for all Kibos from kibo_data."""
    compendium: list[dict[str, Any]] = _load_json(compendium_path)
    char_kibo_rows: list[dict[str, Any]] = _load_json(tables_dir / "char_kibo.json")["rows"]

    char_kibo_ids: set[int] = set()
    for r in char_kibo_rows:
        reward = r.get("unlockReward") or ""
        parts = reward.split("#")
        if len(parts) >= 2 and parts[1].isdigit():
            char_kibo_ids.add(int(parts[1]))

    # Identify evolution groups that are egg-only / egg-pool-exclusive:
    # (a) explore_notice mentions "孵化" (starters + egg-only lines), OR
    # (b) guaranteed in high-tier egg pools (egg_poolitem.json id >= 40000000, rare < 8:
    #     e.g. 曦光之蛋 / 闪耀的奇波蛋 6大蛋池限定：青华幼狐/炽龙仔/宝蓝雏龙/雪球/鹰嘴兽/导电螳)
    egg_only_evo_groups: set[int] = set()
    comp_by_id = {int(e["id"]): e for e in compendium}
    for entry in compendium:
        if entry.get("iconography_show") != 1:
            continue
        notice = entry.get("explore_notice") or ""
        if "孵化" in notice:
            evo = entry.get("evolution") or {}
            gid = evo.get("group_id")
            if gid:
                egg_only_evo_groups.add(int(gid))

    egg_pool_path = tables_dir / "egg_poolitem.json"
    if egg_pool_path.exists():
        egg_pool_rows: list[dict[str, Any]] = _load_json(egg_pool_path)["rows"]
        for row in egg_pool_rows:
            if int(row.get("id") or 0) < 40000000:
                continue
            for col in ("guaranteegroup4", "guaranteegroup5"):
                raw_val = str(row.get(col) or "")
                for part in raw_val.split("|"):
                    pid_s = part.split("#")[0].strip()
                    if pid_s.isdigit():
                        ent = comp_by_id.get(int(pid_s))
                        if ent and ent.get("iconography_show") == 1 and int(ent.get("rare_tier") or 0) < 8:
                            gid = (ent.get("evolution") or {}).get("group_id")
                            if gid:
                                egg_only_evo_groups.add(int(gid))

    kibos: dict[str, dict[str, Any]] = {}
    name_to_ids: dict[str, list[int]] = defaultdict(list)
    skill_to_ids: dict[str, list[int]] = defaultdict(list)

    # Categorized default whitelist lists (for generating protected_rules.yaml)
    mythical_kibos: list[dict[str, Any]] = []
    char_exclusive_kibos: list[dict[str, Any]] = []
    uncatchable_egg_kibos: list[dict[str, Any]] = []

    for entry in compendium:
        pid = int(entry["id"])
        in_codex = int(entry.get("iconography_show") or 0) == 1
        name = (entry.get("name") or "").strip()
        name_shiny = (entry.get("name_shiny") or "").strip()
        name_starcolor = (entry.get("name_starcolor") or "").strip()
        stage = int(entry.get("stage") or 0)
        rare_tier = int(entry.get("rare_tier") or 0)
        is_special = int(entry.get("is_special") or 0) == 1
        is_catchable = bool(entry.get("is_catchable", True))
        notice = (entry.get("explore_notice") or "").strip()

        evo = entry.get("evolution") or {}
        evo_gid = int(evo.get("group_id") or 0)
        evo_gname = (evo.get("group_name") or "").strip()

        sigs = [
            (s.get("name") or "").strip()
            for s in ((entry.get("skills") or {}).get("signature") or [])
            if (s.get("name") or "").strip()
        ]
        raw_row = entry.get("raw_pet_row") or {}
        raw_rec_str = str(raw_row.get("attrRecommend") or "")
        rec_dims: list[str] = []
        for tok in raw_rec_str.split("|"):
            d_key = _ATTR_ENUM_TO_DIM.get(tok.strip())
            if d_key and d_key not in rec_dims:
                rec_dims.append(d_key)

        assets = entry.get("unit_and_assets") or {}
        rec = {
            "id": pid,
            "iconography_num": int(entry.get("iconography_num") or 0),
            "in_codex": in_codex,
            "name": name,
            "name_shiny": name_shiny,
            "name_starcolor": name_starcolor,
            "stage": stage,
            "rare_tier": rare_tier,
            "evo_group_id": evo_gid,
            "evo_group_name": evo_gname,
            "is_special": is_special,
            "is_catchable": is_catchable,
            "is_char_kibo": pid in char_kibo_ids,
            "explore_notice": notice,
            "signature_skills": sigs,
            "recommended_dims": rec_dims,
            "pixel_icon": assets.get("pixel_icon") or "",
            "pixel_icon_shiny": assets.get("pixel_icon_shiny") or "",
        }
        kibos[str(pid)] = rec

        if in_codex and name:
            name_to_ids[name].append(pid)
            for sk in sigs:
                skill_to_ids[sk].append(pid)

            # Classify default protected categories
            # Skip duplicate story clones 500297 (苗鸡 sp) and 500298 (菜鸡 sp) from name whitelist
            # so normal 苗鸡 (500023) / 菜鸡 (500024) are NOT accidentally whitelisted by name!
            if rare_tier >= 8:
                mythical_kibos.append(rec)
            elif (is_special or pid in char_kibo_ids) and pid not in (500297, 500298):
                char_exclusive_kibos.append(rec)
            elif (not is_catchable) or (evo_gid in egg_only_evo_groups) or ("孵化" in notice) or ("好感" in notice):
                uncatchable_egg_kibos.append(rec)

    # Sort ID lists so normal (is_special=False) comes before special clone for duplicate names like 苗鸡/菜鸡
    for k in name_to_ids:
        name_to_ids[k].sort(key=lambda x: (kibos[str(x)]["is_special"], x))
    for k in skill_to_ids:
        skill_to_ids[k].sort(key=lambda x: (kibos[str(x)]["is_special"], x))

    catalog = {
        "meta": {
            "total_kibos": len(kibos),
            "codex_kibos": sum(1 for v in kibos.values() if v["in_codex"]),
            "egg_only_evo_groups": sorted(egg_only_evo_groups),
        },
        "kibos": kibos,
        "name_to_ids": dict(name_to_ids),
        "skill_to_ids": dict(skill_to_ids),
        "default_whitelist_groups": {
            "mythical": [
                {"id": r["id"], "name": r["name"], "rare_tier": r["rare_tier"], "stage": r["stage"]}
                for r in sorted(mythical_kibos, key=lambda x: (x["iconography_num"], x["id"]))
            ],
            "char_and_story_exclusive": [
                {"id": r["id"], "name": r["name"], "rare_tier": r["rare_tier"], "stage": r["stage"]}
                for r in sorted(char_exclusive_kibos, key=lambda x: (x["iconography_num"], x["id"]))
            ],
            "egg_only_or_uncatchable": [
                {"id": r["id"], "name": r["name"], "evo_group": r["evo_group_name"], "stage": r["stage"]}
                for r in sorted(uncatchable_egg_kibos, key=lambda x: (x["iconography_num"], x["id"]))
            ],
        },
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(catalog, f, ensure_ascii=False, indent=2)
    return catalog


def write_default_protected_rules(
    catalog: dict[str, Any],
    out_path: Path = DEFAULT_RULES_OUT,
    overwrite: bool = False,
) -> Path:
    """Write human-editable YAML rules & whitelist file."""
    if out_path.exists() and not overwrite:
        return out_path

    wl = catalog["default_whitelist_groups"]
    mythical_names = [x["name"] for x in wl["mythical"]]
    char_names = [x["name"] for x in wl["char_and_story_exclusive"]]
    egg_names = [x["name"] for x in wl["egg_only_or_uncatchable"]]

    lines = [
        "# =============================================================================",
        "# 奇波自动整理规则与保护白名单（玩家可直接编辑）",
        "# =============================================================================",
        "# 说明：",
        "#   - 命中任意保护条件的奇波都将被自动【强制保留】，绝不会被放生。",
        "#   - 修改本文件后无需重扫，直接运行 `python main.py plan` 即可按新规则重新决策。",
        "# =============================================================================",
        "",
        "# --- 核心整理策略（默认：方案 2 — 推荐属性 >= A 留 Top-3，非推荐属性 >= S 留 Top-2）---",
        "# 常用预设参考：",
        "#   方案 1（全6维均衡）: recommended_min=A(Top-3), non_recommended_min=A(Top-3), only_highest_tier=true",
        "#   方案 2（实战推荐） : recommended_min=A(Top-3), non_recommended_min=S(Top-2), only_highest_tier=false",
        "#   方案 3（顶级S+）  : recommended_min=S(Top-3), non_recommended_min=S(Top-3), only_highest_tier=false",
        "#   方案 4（仅推荐维） : recommended_min=A(Top-3), non_recommended_min=NONE",
        "strategy:",
        "  # 推荐属性（游戏雷达图带粉色点赞的 1~2 维；若某奇波无推荐属性则全 6 维套用本规则）",
        "  recommended_fodder_top_k: 3",
        "  # 推荐属性陪练最低有效评级（可选: \"\" 不限 / B / A / S / SS / SSS）",
        "  recommended_fodder_min_grade: A",
        "",
        "  # 非推荐属性（其余维度）",
        "  non_recommended_fodder_top_k: 2",
        "  # 非推荐属性陪练最低有效评级（可选: \"\" 不限 / B / A / S / SS / SSS / NONE 忽略非推荐维）",
        "  non_recommended_fodder_min_grade: S",
        "",
        "  # 是否每维仅保留当前最高评级梯队（true=已有S时不再留A凑满Top-K；false=允许次高档补齐名额）",
        "  fodder_only_highest_tier: false",
        "",
        "  # 是否同步覆盖同形态稀有奇波（闪光/异色/星彩）的潜能训练陪练需求",
        "  #   true  : 即使普通奇波总评更高，也会为同形态低维闪/异/星奇波保留所需高维普通陪练",
        "  cover_rare_variant_training: true",
        "",
        "  # 特殊奇波（剧情/特殊标签）是否不抢占同种普通奇波的「资质最佳」基准（特殊奇波本身仍强制保留）",
        "  exclude_special_from_anchor: true",
        "",
        "  # 评选同种「资质最佳奇波」的排序模式：",
        "  #   total_score : 优先比较游戏显示的「总评数值」（如 8297 > 6689），同分再比六维之和与推荐属性",
        "  #   six_dim_sum : 优先比较六维评级之和，同分再比总评数值与推荐属性",
        "  best_ranking_mode: total_score",
        "",
        "  # 稀有奇波（闪光/异色/星彩）是否参与角逐同种的「最佳资质基准」",
        "  #   true  : 若稀有奇波本身资质最高，普通奇波只需和它比六维即可",
        "  #   false : 除保护稀有奇波外，还额外在普通奇波中选一只资质最佳作为基准",
        "  rare_participates_as_anchor: true",
        "",
        "  # 稀有奇波与家园/出战奇波是否占用潜能训练陪练名额（强烈建议 false，避免舍不得喂或不可选）",
        "  rare_counts_toward_fodder_quota: false",
        "",
        "  # 是否自动给「决定保留但尚未上锁」的奇波打上锁（默认关闭，仅勾选待放生奇波）",
        "  auto_lock_kept_kibos: false",
        "",
        "  # 阶别保护阈值：petrare >= 此值的奇波一律强制保留（8=幻兽/区域圣兽, 9=传说幻兽）",
        "  # 如希望连 6 阶稀有奇波也全部无条件保留，可改为 6",
        "  protect_min_rare_tier: 8",
        "",
        "  # 识别置信度保护阈值：物种或六维识别置信度低于此值时转人工复核，绝不自动放生",
        "  min_species_confidence: 0.55",
        "",
        "  # 跳过的箱号（例如 [\"01\"]）：这些箱子里的奇波不会被勾选放生（仍参与全局最佳对比）",
        "  skip_release_boxes: []",
        "",
        "# --- 保护白名单（按奇波名称或 pet_id 匹配，支持自由增删）---",
        "whitelist:",
        "  # 1. 幻兽与传说级奇波（rare_tier >= 8）",
        "  mythical_names:",
    ]
    for name in mythical_names:
        lines.append(f"    - {name}")

    lines += [
        "",
        "  # 2. 角色好感 / 主线剧情专属特殊奇波（无法大世界星结或唯一获得）",
        "  char_and_story_names:",
    ]
    for name in char_names:
        lines.append(f"    - {name}")

    lines += [
        "",
        "  # 3. 无法从大世界星结的奇波（御三家全进化链 + 仅限奇波蛋孵化全进化链）",
        "  uncatchable_egg_names:",
    ]
    for name in egg_names:
        lines.append(f"    - {name}")

    lines += [
        "",
        "  # 4. 玩家自定义额外保护名单（可填写奇波中文原名，如：- 小雪狼）",
        "  custom_names: []",
        "",
        "  # 5. 按 pet_id 精确保护（可选，如：- 500056）",
        "  custom_pet_ids: []",
        "",
        "  # 6. 手动排除出白名单的奇波名（如果某只奇波后续版本开放大世界星结且你想允许整理，写在这里）",
        "  exclude_names: []",
        "",
    ]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return out_path


def load_catalog(path: Path = DEFAULT_CATALOG_OUT) -> dict[str, Any]:
    if not path.exists():
        return build_catalog(out_path=path)
    return _load_json(path)


def load_rules(path: Path = DEFAULT_RULES_OUT) -> dict[str, Any]:
    if not path.exists():
        cat = load_catalog()
        write_default_protected_rules(cat, out_path=path)
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


if __name__ == "__main__":
    cat = build_catalog()
    write_default_protected_rules(cat, overwrite=True)
    print(f"Built catalog: {cat['meta']['codex_kibos']} codex kibos -> {DEFAULT_CATALOG_OUT}")
    wl = cat["default_whitelist_groups"]
    print(
        f"Default whitelist: mythical={len(wl['mythical'])}, "
        f"char_story={len(wl['char_and_story_exclusive'])}, "
        f"egg_uncatchable={len(wl['egg_only_or_uncatchable'])} -> {DEFAULT_RULES_OUT}"
    )
