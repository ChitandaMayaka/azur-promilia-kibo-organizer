"""Rule management: shipped defaults + user overrides, presets, validation, and atomic save.

Separating `data/default_rules.yaml` (shipped with each release) from
`config/protected_rules.yaml` (user-editable) ensures that upgrading to a newer
portable release automatically adds newly discovered mythical / egg-only Kibos
and new strategy keys without overwriting the player's custom whitelist or tweaks.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

import yaml

from .paths import get_default_rules_path, get_user_rules_path

VALID_MIN_GRADES = {"", "F", "E", "D", "C", "B", "A", "S", "SS", "SSS", "NONE"}
VALID_RANKING_MODES = {"recommended_first", "total_score", "six_dim_sum"}

DEFAULT_STRATEGY: dict[str, Any] = {
    "recommended_fodder_top_k": 3,
    "recommended_fodder_min_grade": "A",
    "non_recommended_fodder_top_k": 2,
    "non_recommended_fodder_min_grade": "S",
    "fodder_only_highest_tier": False,
    "cover_rare_variant_training": True,
    "exclude_special_from_anchor": True,
    "merge_growth_stages": True,
    "best_ranking_mode": "recommended_first",
    "rare_participates_as_anchor": True,
    "rare_counts_toward_fodder_quota": False,
    "auto_lock_kept_kibos": False,
    "protect_min_rare_tier": 8,
    "min_species_confidence": 0.55,
    "skip_release_boxes": [],
}

STRATEGY_PRESETS: list[dict[str, Any]] = [
    {
        "id": "plan1",
        "name": "方案 1：全 6 维均衡",
        "tagline": "仅留最高梯队，6 维一视同仁",
        "description": "推荐与非推荐属性均保留 ≥A 且仅保留每维最高评级梯队（已有 S 时不再留 A 凑数），适合想兼顾全 6 维又控仓的玩家。",
        "strategy": {
            "recommended_fodder_top_k": 3,
            "recommended_fodder_min_grade": "A",
            "non_recommended_fodder_top_k": 3,
            "non_recommended_fodder_min_grade": "A",
            "fodder_only_highest_tier": True,
        },
    },
    {
        "id": "plan2",
        "name": "方案 2：实战推荐（默认）",
        "tagline": "推荐维 ≥A 留 Top-3，非推荐维 ≥S 留 Top-2",
        "description": "聚焦官方推荐核心属性（≥A 留 3 只），非推荐属性只保留稀缺的 S+ 高评级（≥S 留 2 只），兼顾培养效率与大量清仓。",
        "strategy": {
            "recommended_fodder_top_k": 3,
            "recommended_fodder_min_grade": "A",
            "non_recommended_fodder_top_k": 2,
            "non_recommended_fodder_min_grade": "S",
            "fodder_only_highest_tier": False,
        },
    },
    {
        "id": "plan3",
        "name": "方案 3：顶级 S+ 精简",
        "tagline": "全 6 维仅留 ≥S 顶级陪练",
        "description": "全 6 维仅保留 S/SS/SSS 顶级潜能陪练（每维 Top-3），适合中后期深度冲毕业、大幅释放仓库空间。",
        "strategy": {
            "recommended_fodder_top_k": 3,
            "recommended_fodder_min_grade": "S",
            "non_recommended_fodder_top_k": 3,
            "non_recommended_fodder_min_grade": "S",
            "fodder_only_highest_tier": False,
        },
    },
    {
        "id": "plan4",
        "name": "方案 4：仅看推荐维",
        "tagline": "只留推荐维 ≥A，忽略非推荐维",
        "description": "只保留官方推荐属性 ≥A 的 Top-3 陪练，完全忽略非推荐属性，最大化释放仓库格子。",
        "strategy": {
            "recommended_fodder_top_k": 3,
            "recommended_fodder_min_grade": "A",
            "non_recommended_fodder_top_k": 0,
            "non_recommended_fodder_min_grade": "NONE",
            "fodder_only_highest_tier": False,
        },
    },
]

_PRESET_BY_ID = {p["id"]: p for p in STRATEGY_PRESETS}


def _dedup_str_list(items: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for x in items or []:
        s = str(x).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _dedup_int_list(items: Any) -> list[int]:
    out: list[int] = []
    seen: set[int] = set()
    for x in items or []:
        s = str(x).strip()
        if s.isdigit():
            v = int(s)
            if v not in seen:
                seen.add(v)
                out.append(v)
    return out


def _norm_grade(val: Any, default: str) -> str:
    if val is None:
        return ""
    s = str(val).strip().upper()
    if s in ("OFF", "DISABLE", "DISABLED"):
        s = "NONE"
    if s not in VALID_MIN_GRADES:
        return default
    return s


def sanitize_rules(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a rules dict into canonical form."""
    st_in = dict((raw or {}).get("strategy") or {})
    st: dict[str, Any] = copy.deepcopy(DEFAULT_STRATEGY)

    # Support legacy train_fodder_top_k gracefully
    if "train_fodder_top_k" in st_in and "recommended_fodder_top_k" not in st_in:
        legacy_k = max(0, int(st_in["train_fodder_top_k"]))
        st["recommended_fodder_top_k"] = legacy_k
        st["non_recommended_fodder_top_k"] = min(legacy_k, 2)

    for k in ("recommended_fodder_top_k", "non_recommended_fodder_top_k", "protect_min_rare_tier"):
        if k in st_in and st_in[k] is not None:
            st[k] = max(0, min(20, int(st_in[k])))

    if "recommended_fodder_min_grade" in st_in:
        st["recommended_fodder_min_grade"] = _norm_grade(st_in["recommended_fodder_min_grade"], "A")
    if "non_recommended_fodder_min_grade" in st_in:
        st["non_recommended_fodder_min_grade"] = _norm_grade(st_in["non_recommended_fodder_min_grade"], "S")

    for k in (
        "fodder_only_highest_tier",
        "cover_rare_variant_training",
        "exclude_special_from_anchor",
        "merge_growth_stages",
        "rare_participates_as_anchor",
        "rare_counts_toward_fodder_quota",
        "auto_lock_kept_kibos",
    ):
        if k in st_in and st_in[k] is not None:
            st[k] = bool(st_in[k])

    if "best_ranking_mode" in st_in:
        rm = str(st_in["best_ranking_mode"]).strip()
        if rm in VALID_RANKING_MODES:
            st["best_ranking_mode"] = rm

    if "min_species_confidence" in st_in and st_in["min_species_confidence"] is not None:
        st["min_species_confidence"] = max(0.0, min(1.0, float(st_in["min_species_confidence"])))

    if "skip_release_boxes" in st_in:
        boxes: list[str] = []
        seen_b: set[str] = set()
        for x in st_in.get("skip_release_boxes") or []:
            s = str(x).strip()
            if s:
                bn = s.zfill(2) if s.isdigit() else s
                if bn not in seen_b:
                    seen_b.add(bn)
                    boxes.append(bn)
        st["skip_release_boxes"] = boxes

    wl_in = dict((raw or {}).get("whitelist") or {})
    wl = {
        "mythical_names": _dedup_str_list(wl_in.get("mythical_names")),
        "char_and_story_names": _dedup_str_list(wl_in.get("char_and_story_names")),
        "uncatchable_egg_names": _dedup_str_list(wl_in.get("uncatchable_egg_names")),
        "custom_names": _dedup_str_list(wl_in.get("custom_names")),
        "custom_pet_ids": _dedup_int_list(wl_in.get("custom_pet_ids")),
        "exclude_names": _dedup_str_list(wl_in.get("exclude_names")),
    }
    return {"strategy": st, "whitelist": wl}


def merge_rules(defaults: dict[str, Any], user_cfg: dict[str, Any] | None) -> dict[str, Any]:
    """Merge user overrides on top of shipped defaults without losing new built-in protections."""
    base = sanitize_rules(defaults)
    if not user_cfg:
        return base
    user = sanitize_rules(user_cfg)

    merged_st = copy.deepcopy(base["strategy"])
    raw_user_st = (user_cfg or {}).get("strategy") or {}
    for k in raw_user_st:
        if k in user["strategy"]:
            merged_st[k] = user["strategy"][k]
    if "train_fodder_top_k" in raw_user_st and "recommended_fodder_top_k" not in raw_user_st:
        merged_st["recommended_fodder_top_k"] = user["strategy"]["recommended_fodder_top_k"]
        merged_st["non_recommended_fodder_top_k"] = user["strategy"]["non_recommended_fodder_top_k"]

    merged_wl: dict[str, Any] = {}
    # Built-in protection groups: union defaults + user so app updates seamlessly protect new Kibos
    for k in ("mythical_names", "char_and_story_names", "uncatchable_egg_names"):
        merged_wl[k] = _dedup_str_list(base["whitelist"][k] + user["whitelist"][k])
    # User-owned lists: taken directly from user config
    raw_user_wl = (user_cfg or {}).get("whitelist") or {}
    merged_wl["custom_names"] = user["whitelist"]["custom_names"] if "custom_names" in raw_user_wl else base["whitelist"]["custom_names"]
    merged_wl["custom_pet_ids"] = user["whitelist"]["custom_pet_ids"] if "custom_pet_ids" in raw_user_wl else base["whitelist"]["custom_pet_ids"]
    merged_wl["exclude_names"] = user["whitelist"]["exclude_names"] if "exclude_names" in raw_user_wl else base["whitelist"]["exclude_names"]

    return {"strategy": merged_st, "whitelist": merged_wl}


def detect_active_preset(strategy: dict[str, Any]) -> str:
    """Return matching preset id ('plan1'..'plan4') or 'custom'."""
    for preset in STRATEGY_PRESETS:
        ps = preset["strategy"]
        matched = True
        for k, v in ps.items():
            cur = strategy.get(k)
            if k.endswith("_min_grade"):
                if _norm_grade(cur, "") != _norm_grade(v, ""):
                    matched = False
                    break
                # When non-recommended is NONE, top_k doesn't matter
                continue
            if k == "non_recommended_fodder_top_k" and _norm_grade(ps.get("non_recommended_fodder_min_grade"), "") == "NONE":
                continue
            if cur != v:
                matched = False
                break
        if matched:
            return preset["id"]
    return "custom"


def apply_preset_to_rules(rules: dict[str, Any], preset_id: str) -> dict[str, Any]:
    if preset_id not in _PRESET_BY_ID:
        raise ValueError(f"未知的策略预设: {preset_id}")
    updated = copy.deepcopy(rules)
    updated.setdefault("strategy", {}).update(_PRESET_BY_ID[preset_id]["strategy"])
    return sanitize_rules(updated)


def format_rules_yaml(rules: dict[str, Any]) -> str:
    """Render canonical rules dict to clean, human-editable YAML with Chinese comments."""
    r = sanitize_rules(rules)
    st = r["strategy"]
    wl = r["whitelist"]

    def _yval(v: Any) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, str):
            if v == "":
                return '""'
            return v
        if isinstance(v, list):
            if not v:
                return "[]"
            return "[" + ", ".join(f'"{x}"' if isinstance(x, str) else str(x) for x in v) + "]"
        return str(v)

    lines = [
        "# =============================================================================",
        "# 奇波自动整理规则与保护白名单（支持在桌面界面编辑，也可直接手动编辑）",
        "# =============================================================================",
        "# 说明：",
        "#   - 命中任意保护条件的奇波都将被自动【强制保留】，绝不会被放生。",
        "#   - 修改本文件后无需重扫，直接重新计算（或运行 `python main.py plan`）即可生效。",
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
        f"  recommended_fodder_top_k: {_yval(st['recommended_fodder_top_k'])}",
        "  # 推荐属性陪练最低有效评级（可选: \"\" 不限 / B / A / S / SS / SSS）",
        f"  recommended_fodder_min_grade: {_yval(st['recommended_fodder_min_grade'])}",
        "",
        "  # 非推荐属性（其余维度）",
        f"  non_recommended_fodder_top_k: {_yval(st['non_recommended_fodder_top_k'])}",
        "  # 非推荐属性陪练最低有效评级（可选: \"\" 不限 / B / A / S / SS / SSS / NONE 忽略非推荐维）",
        f"  non_recommended_fodder_min_grade: {_yval(st['non_recommended_fodder_min_grade'])}",
        "",
        "  # 是否每维仅保留当前最高评级梯队（true=已有S时不再留A凑满Top-K；false=允许次高档补齐名额）",
        f"  fodder_only_highest_tier: {_yval(st['fodder_only_highest_tier'])}",
        "",
        "  # 是否同步覆盖同形态稀有奇波（闪光/异色/星彩）的潜能训练陪练需求",
        f"  cover_rare_variant_training: {_yval(st['cover_rare_variant_training'])}",
        "",
        "  # 特殊奇波（剧情/特殊标签）是否不抢占同种普通奇波的「资质最佳」基准（特殊奇波本身仍强制保留）",
        f"  exclude_special_from_anchor: {_yval(st['exclude_special_from_anchor'])}",
        "",
        "  # 除强制保护的特殊/幻兽/蛋池奇波外，是否将同一进化系的不同成长阶段合并挑选资质（且每个阶段最少保留 1 只）",
        f"  merge_growth_stages: {_yval(st['merge_growth_stages'])}",
        "",
        "  # 评选同种「资质最佳奇波」的排序模式：recommended_first（推荐资质优先，默认） / total_score（总评优先） / six_dim_sum（六维和优先）",
        f"  best_ranking_mode: {_yval(st['best_ranking_mode'])}",
        "",
        "  # 稀有奇波（闪光/异色/星彩）是否参与角逐同种的「最佳资质基准」",
        f"  rare_participates_as_anchor: {_yval(st['rare_participates_as_anchor'])}",
        "",
        "  # 稀有奇波与家园/出战奇波是否占用潜能训练陪练名额（强烈建议 false）",
        f"  rare_counts_toward_fodder_quota: {_yval(st['rare_counts_toward_fodder_quota'])}",
        "",
        "  # 是否自动给「决定保留但尚未上锁」的奇波打上锁（默认关闭，仅勾选待放生奇波）",
        f"  auto_lock_kept_kibos: {_yval(st['auto_lock_kept_kibos'])}",
        "",
        "  # 阶别保护阈值：petrare >= 此值的奇波一律强制保留（8=幻兽/区域圣兽, 9=传说幻兽）",
        f"  protect_min_rare_tier: {_yval(st['protect_min_rare_tier'])}",
        "",
        "  # 识别置信度保护阈值：物种或六维识别置信度低于此值时转人工复核，绝不自动放生",
        f"  min_species_confidence: {_yval(st['min_species_confidence'])}",
        "",
        "  # 跳过的箱号（例如 [\"01\"]）：这些箱子里的奇波不会被勾选放生（仍参与全局最佳对比）",
        f"  skip_release_boxes: {_yval(st['skip_release_boxes'])}",
        "",
        "# --- 保护白名单（按奇波名称或 pet_id 匹配，支持自由增删）---",
        "whitelist:",
        "  # 1. 幻兽与传说级奇波（rare_tier >= 8）",
        "  mythical_names:" + (" []" if not wl["mythical_names"] else ""),
    ]
    for name in wl["mythical_names"]:
        lines.append(f"    - {name}")
    lines += [
        "",
        "  # 2. 角色好感 / 主线剧情专属特殊奇波（无法大世界星结或唯一获得）",
        "  char_and_story_names:" + (" []" if not wl["char_and_story_names"] else ""),
    ]
    for name in wl["char_and_story_names"]:
        lines.append(f"    - {name}")
    lines += [
        "",
        "  # 3. 无法从大世界星结的奇波（御三家全进化链 + 蛋池限定奇波全进化链）",
        "  uncatchable_egg_names:" + (" []" if not wl["uncatchable_egg_names"] else ""),
    ]
    for name in wl["uncatchable_egg_names"]:
        lines.append(f"    - {name}")
    lines += [
        "",
        "  # 4. 玩家自定义额外保护名单（可填写奇波中文原名，如：- 小雪狼）",
        "  custom_names:" + (" []" if not wl["custom_names"] else ""),
    ]
    for name in wl["custom_names"]:
        lines.append(f"    - {name}")
    lines += [
        "",
        "  # 5. 按 pet_id 精确保护（可选，如：- 500056）",
        "  custom_pet_ids:" + (" []" if not wl["custom_pet_ids"] else ""),
    ]
    for pid in wl["custom_pet_ids"]:
        lines.append(f"    - {pid}")
    lines += [
        "",
        "  # 6. 手动排除出白名单的奇波名（如果某只奇波后续版本开放大世界星结且你想允许整理，写在这里）",
        "  exclude_names:" + (" []" if not wl["exclude_names"] else ""),
    ]
    for name in wl["exclude_names"]:
        lines.append(f"    - {name}")
    lines.append("")
    return "\n".join(lines)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def save_user_rules(rules: dict[str, Any], user_path: Path | None = None) -> Path:
    """Atomically write validated rules to user config/protected_rules.yaml."""
    target = user_path or get_user_rules_path()
    _atomic_write_text(target, format_rules_yaml(rules))
    return target


def load_yaml_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def build_default_rules_from_catalog(catalog: dict[str, Any]) -> dict[str, Any]:
    wl = (catalog or {}).get("default_whitelist_groups") or {}
    return sanitize_rules(
        {
            "strategy": copy.deepcopy(DEFAULT_STRATEGY),
            "whitelist": {
                "mythical_names": [x["name"] for x in (wl.get("mythical") or [])],
                "char_and_story_names": [x["name"] for x in (wl.get("char_and_story_exclusive") or [])],
                "uncatchable_egg_names": [x["name"] for x in (wl.get("egg_only_or_uncatchable") or [])],
                "custom_names": [],
                "custom_pet_ids": [],
                "exclude_names": [],
            },
        }
    )


def load_effective_rules(
    user_path: Path | None = None,
    default_path: Path | None = None,
    catalog: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Load merged effective rules (shipped defaults + user overrides).

    If user config does not exist yet (first launch of portable release), it is
    automatically created from defaults so the user can edit it right away.
    """
    d_path = default_path or get_default_rules_path()
    u_path = user_path or get_user_rules_path()

    defaults_raw = load_yaml_file(d_path)
    if not defaults_raw and catalog is not None:
        defaults_raw = build_default_rules_from_catalog(catalog)

    if not u_path.exists():
        # First-launch bootstrap: materialize editable user rules file
        eff = sanitize_rules(defaults_raw)
        save_user_rules(eff, u_path)
        return eff

    user_raw = load_yaml_file(u_path)
    if not defaults_raw:
        return sanitize_rules(user_raw)
    return merge_rules(defaults_raw, user_raw)


def load_manual_overrides(run_dir: Path) -> dict[str, str]:
    """Load per-run manual uid -> 'KEEP' | 'RELEASE' overrides."""
    fp = run_dir / "overrides.json"
    if not fp.exists():
        return {}
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, str] = {}
    for uid, act in data.items():
        s_act = str(act).strip().upper()
        if s_act in ("KEEP", "RELEASE"):
            out[str(uid)] = s_act
    return out


def save_manual_overrides(run_dir: Path, overrides: dict[str, str]) -> Path:
    """Atomically persist per-run manual overrides."""
    clean = {
        str(uid): str(act).strip().upper()
        for uid, act in (overrides or {}).items()
        if str(act).strip().upper() in ("KEEP", "RELEASE")
    }
    fp = run_dir / "overrides.json"
    _atomic_write_text(fp, json.dumps(clean, ensure_ascii=False, indent=2))
    return fp
