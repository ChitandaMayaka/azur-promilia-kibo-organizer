"""Build Kibo catalog & default editable whitelist from unpacked kibo_data/tables."""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    _root = str(Path(__file__).resolve().parents[1])
    if _root not in sys.path:
        sys.path.insert(0, _root)
    from src.paths import (
        get_app_dir,
        get_catalog_path,
        get_default_rules_path,
        get_user_rules_path,
    )
    from src.rules_store import (
        build_default_rules_from_catalog,
        load_effective_rules,
        save_user_rules,
    )
else:
    from .paths import (
        get_app_dir,
        get_catalog_path,
        get_default_rules_path,
        get_user_rules_path,
    )
    from .rules_store import (
        build_default_rules_from_catalog,
        load_effective_rules,
        save_user_rules,
    )

ORGANIZER_ROOT = get_app_dir()
REPO_ROOT = ORGANIZER_ROOT.parent
DEFAULT_TABLES_DIR = REPO_ROOT / "kibo_data" / "tables"
DEFAULT_COMPENDIUM = REPO_ROOT / "kibo_data" / "kibo_compendium.json"
DEFAULT_CATALOG_OUT = get_catalog_path()
DEFAULT_SHIPPED_RULES_OUT = get_default_rules_path()
DEFAULT_RULES_OUT = get_user_rules_path()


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
    out_path: Path | None = None,
    overwrite: bool = False,
) -> Path:
    """Write human-editable YAML rules & whitelist file."""
    target = out_path or get_user_rules_path()
    if target.exists() and not overwrite:
        return target
    defaults = build_default_rules_from_catalog(catalog)
    return save_user_rules(defaults, target)


def write_shipped_default_rules(
    catalog: dict[str, Any],
    out_path: Path | None = None,
) -> Path:
    """Write read-only shipped defaults to data/default_rules.yaml."""
    target = out_path or (get_app_dir() / "data" / "default_rules.yaml")
    defaults = build_default_rules_from_catalog(catalog)
    return save_user_rules(defaults, target)


def load_catalog(path: Path | None = None) -> dict[str, Any]:
    target = path or get_catalog_path()
    if not target.exists():
        return build_catalog(out_path=target)
    return _load_json(target)


def load_rules(path: Path | None = None) -> dict[str, Any]:
    user_path = path or get_user_rules_path()
    cat = load_catalog()
    return load_effective_rules(user_path=user_path, catalog=cat)


if __name__ == "__main__":
    cat = build_catalog()
    shipped = write_shipped_default_rules(cat)
    user_p = write_default_protected_rules(cat, overwrite=True)
    print(f"Built catalog: {cat['meta']['codex_kibos']} codex kibos -> {DEFAULT_CATALOG_OUT}")
    wl = cat["default_whitelist_groups"]
    print(
        f"Default whitelist: mythical={len(wl['mythical'])}, "
        f"char_story={len(wl['char_and_story_exclusive'])}, "
        f"egg_uncatchable={len(wl['egg_only_or_uncatchable'])} -> {shipped} & {user_p}"
    )
