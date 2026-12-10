from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any


GRADE_ORDER: dict[str, int] = {
    "F": 1,
    "E": 2,
    "D": 3,
    "C": 4,
    "B": 5,
    "A": 6,
    "S": 7,
    "SS": 8,
    "SSS": 9,
}

ORDER_TO_GRADE: dict[int, str] = {v: k for k, v in GRADE_ORDER.items()}

STAT_DIMS: tuple[str, ...] = ("hp", "atk", "def", "brk", "crit", "overlimit")

STAT_DIM_NAMES_ZH: dict[str, str] = {
    "hp": "生命",
    "atk": "攻击",
    "def": "防御",
    "brk": "破韧值",
    "crit": "暴击率",
    "overlimit": "超限强度",
}


def grade_to_int(grade: str | None) -> int:
    if not grade:
        return 0
    return GRADE_ORDER.get(grade.strip().upper(), 0)


@dataclass
class StatValue:
    grade: str = ""          # F..SSS
    grade_num: int = 0       # 1..9
    raw_value: str = ""      # e.g. "2,450", "41.5%"
    ocr_raw: str = ""
    confidence: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "StatValue":
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


@dataclass
class KiboRecord:
    # Location in 奇波小屋
    uid: str                           # unique scan id, e.g. "B01_R0_C3"
    box_index: int                     # 0-based order visited
    box_num: str                       # e.g. "01", "03", "06"
    box_label: str                     # e.g. "01 金冠"
    row: int                           # 0..4
    col: int                           # 0..5

    # Species identity (growth stage = distinct pet_id!)
    pet_id: int | None = None
    species_name: str = ""             # canonical name from pet.json, e.g. "火灵仔"
    stage: int = 0
    rare_tier: int = 0
    evo_group_name: str = ""
    raw_name_ocr: str = ""
    raw_skill_ocr: str = ""
    matched_by: str = ""               # "skill+name" | "skill" | "name" | "pixel" | "unknown"
    species_confidence: float = 0.0
    is_renamed: bool = False

    # Rating & stats
    total_grade: str = ""              # F..SSS
    total_score: int = 0               # e.g. 3271, 8297
    level: int = 0                     # e.g. 1, 52, 60
    stats: dict[str, StatValue] = field(default_factory=dict)
    stats_valid: bool = False          # True iff all 6 dims parsed with valid grade

    # Rare & state flags
    is_shiny: bool = False             # 异色
    is_starcolor: bool = False         # 星彩
    is_flash: bool = False             # 闪光
    has_unknown_rare_badge: bool = False
    rare_signals: list[str] = field(default_factory=list)

    is_locked: bool = False            # 右侧锁图标 / 格子金锁
    is_deployed: bool = False          # 家园中 / 出战中 / 编队中 (游戏内不可选放生)
    deploy_status: str = ""            # 具体状态标签，如 "家园中" / "出战中" / "角色出战气泡"

    # Visual fingerprint for double-check before locking / releasing
    slot_phash: str = ""
    slot_thumb_path: str = ""          # relative path under run dir
    detail_thumb_path: str = ""

    # Diagnostics
    parse_warnings: list[str] = field(default_factory=list)

    @property
    def is_rare_variant(self) -> bool:
        return self.is_shiny or self.is_starcolor or self.is_flash or self.has_unknown_rare_badge

    @property
    def six_dim_sum(self) -> int:
        return sum(self.stats[d].grade_num for d in STAT_DIMS if d in self.stats)

    def grade_vector(self) -> tuple[int, ...]:
        return tuple(self.stats[d].grade_num if d in self.stats else 0 for d in STAT_DIMS)

    def grade_summary(self) -> str:
        return "/".join(self.stats[d].grade or "?" for d in STAT_DIMS)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["stats"] = {k: v.to_dict() for k, v in self.stats.items()}
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "KiboRecord":
        stats_raw = d.get("stats", {})
        stats = {k: StatValue.from_dict(v) for k, v in stats_raw.items()}
        kwargs = {k: d[k] for k in cls.__dataclass_fields__ if k in d and k != "stats"}
        return cls(stats=stats, **kwargs)


@dataclass
class DecisionItem:
    uid: str
    action: str                        # "KEEP" | "RELEASE" | "REVIEW"
    need_lock: bool                    # True if action in ("KEEP", "REVIEW") and not yet locked
    category: str                      # e.g. "RARE", "WHITELIST", "DEPLOYED", "LOCKED", "BEST", "FODDER_TOP3", "REVIEW", "RELEASE"
    reasons: list[str] = field(default_factory=list)
    anchor_uid: str | None = None      # best kibo uid in same pet_id group
    beaten_dims: list[str] = field(default_factory=list)  # dims higher than anchor

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "DecisionItem":
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})
