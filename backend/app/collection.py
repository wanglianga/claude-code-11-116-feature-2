"""构筑台使用的虚构收藏、领队与构筑规则集（全部本地虚构，无收费/交易）。

设计要点（对题）：
- 每张副本有全库唯一的“副本号”seq、牌名、类别集合 categories、非负整数稀有度 rarity；
  同名副本的牌面（battle_card_id）与类别集合完全相同，稀有度可逐张不同。
- 同名副本的 seq 连续成块（见 SEED_GROUPS 顺序发号），修复求解器按牌名分组 DP 时，
  已处理副本在全局副本号序列上恰好构成前缀，保证三号目标序的字典序比较严格成立。
- 多标签牌对所有所属类别分别计数；领队允许类别同时限制主牌区与备牌区，
  双标签牌必须“全部类别都被允许”，不能任选其一。
- battle_card_id 是该副本进入对战后映射到 cards.py 对战牌库的牌面，
  构筑域（类别/稀有度）与对战域（费用/攻防）借此解耦。
"""
from __future__ import annotations

from dataclasses import dataclass, field


# 类别码：red 红 / blue 蓝 / green 绿 / neutral 中立
ALL_CATEGORIES = ("red", "blue", "green", "neutral")
CATEGORY_LABELS = {
    "red": "红",
    "blue": "蓝",
    "green": "绿",
    "neutral": "中立",
}

# 三区序：收藏(0) < 主牌(1) < 备牌(2)，修复并列裁决按此序
ZONE_COLLECTION = "collection"
ZONE_MAIN = "main"
ZONE_SIDE = "side"
ZONE_ORDER = (ZONE_COLLECTION, ZONE_MAIN, ZONE_SIDE)
ZONE_RANK = {zone: idx for idx, zone in enumerate(ZONE_ORDER)}
ZONE_LABELS = {ZONE_COLLECTION: "收藏", ZONE_MAIN: "主牌", ZONE_SIDE: "备牌"}


@dataclass(frozen=True)
class CollectibleDef:
    """一个牌名的牌面定义；同名副本共享。"""

    name: str
    categories: tuple[str, ...]
    battle_card_id: str
    # 每张副本的稀有度（长度即副本数）
    rarities: tuple[int, ...]


@dataclass(frozen=True)
class LeaderDef:
    leader_id: str
    name: str
    allowed_categories: frozenset[str]
    text: str


@dataclass(frozen=True)
class ConditionRule:
    """条件规则：主牌含 if_category 类时，至少要有 k 张 then_category 类。"""

    if_category: str
    then_category: str
    k: int


@dataclass(frozen=True)
class RuleSetDef:
    rules_set_id: str
    name: str
    main_size: int
    side_size: int
    same_name_limit: int
    main_category_caps: dict[str, int]
    conditions: tuple[ConditionRule, ...] = field(default_factory=tuple)


# ---------------------------------------------------------------- 虚构收藏牌面
# 顺序即发号顺序：每个牌名的副本连续占号（R1,R2 / B1..B4 / G1..G3 ……）
SEED_GROUPS: tuple[CollectibleDef, ...] = (
    # 赤焰兵（红）R1,R2,R3
    CollectibleDef("赤焰兵", ("red",), "recruit", (0, 1, 1)),
    # 赤焰督军（红）
    CollectibleDef("赤焰督军", ("red",), "knight", (2, 3)),
    # 碧波卫（蓝）B1..B4，B3 稀有度 1
    CollectibleDef("碧波卫", ("blue",), "spearman", (0, 0, 1, 2)),
    # 翠风使（绿）G1..G3，G2 稀有度 3
    CollectibleDef("翠风使", ("green",), "wolf", (0, 3, 2)),
    # 紫电骑士（红/蓝 双标签）
    CollectibleDef("紫电骑士", ("red", "blue"), "knight", (1, 2, 2)),
    # 青岚猎手（蓝/绿 双标签）
    CollectibleDef("青岚猎手", ("blue", "green"), "spearman", (1, 1, 2)),
    # 金晖龙（红/绿 双标签）
    CollectibleDef("金晖龙", ("red", "green"), "giant", (3, 3)),
    # 原石傀儡（中立）
    CollectibleDef("原石傀儡", ("neutral",), "shield_guard", (1, 1)),
    # 火花术士（红/中立 双标签）
    CollectibleDef("火花术士", ("red", "neutral"), "spark", (0, 1)),
    # 潮汐祭司（蓝/中立 双标签）
    CollectibleDef("潮汐祭司", ("blue", "neutral"), "guard_trainee", (0, 2)),
)


@dataclass(frozen=True)
class SeededCopy:
    seq: int
    name: str
    categories: tuple[str, ...]
    rarity: int
    battle_card_id: str


def build_seed_copies() -> list[SeededCopy]:
    """按 SEED_GROUPS 顺序发号，返回副本号 1..N 的完整收藏（同名连续成块）。"""
    copies: list[SeededCopy] = []
    seq = 0
    for group in SEED_GROUPS:
        for rarity in group.rarities:
            seq += 1
            copies.append(
                SeededCopy(
                    seq=seq,
                    name=group.name,
                    categories=group.categories,
                    rarity=rarity,
                    battle_card_id=group.battle_card_id,
                )
            )
    # 不变量自检：同名副本号连续
    seen_ranges: dict[str, tuple[int, int]] = {}
    for c in copies:
        if c.name in seen_ranges:
            lo, hi = seen_ranges[c.name]
            seen_ranges[c.name] = (lo, max(hi, c.seq))
        else:
            seen_ranges[c.name] = (c.seq, c.seq)
    named = sorted(copies, key=lambda c: c.seq)
    for name, (lo, hi) in seen_ranges.items():
        actual = [c.seq for c in named if c.name == name]
        assert actual == list(range(lo, hi + 1)), f"收藏发号破坏同名连续性：{name}"
    return copies


# ---------------------------------------------------------------- 领队
LEADERS: dict[str, LeaderDef] = {
    "leader_red_feather": LeaderDef(
        "leader_red_feather",
        "红翎队长",
        frozenset({"red", "blue", "neutral"}),
        "允许红、蓝、中立类别；绿类牌（含带绿标签的多标签牌）不得进入主备区。",
    ),
    "leader_green_banner": LeaderDef(
        "leader_green_banner",
        "翠旗队长",
        frozenset({"green", "blue", "neutral"}),
        "允许绿、蓝、中立类别；红类牌（含带红标签的多标签牌）不得进入主备区。",
    ),
    "leader_all": LeaderDef(
        "leader_all",
        "万象领队",
        frozenset(ALL_CATEGORIES),
        "允许全部类别。",
    ),
}


# ---------------------------------------------------------------- 构筑规则集
RULE_SETS: dict[str, RuleSetDef] = {
    # 与题面例子同参数：主 4、备 1、同名总限 3、红类主牌至多 1
    "rs_standard": RuleSetDef(
        rules_set_id="rs_standard",
        name="标准赛制",
        main_size=4,
        side_size=1,
        same_name_limit=3,
        main_category_caps={"red": 1, "blue": 4, "green": 2, "neutral": 4},
        conditions=(ConditionRule("red", "blue", 1),),
    ),
    # 密标赛制：更紧的类别上限与两条条件规则，专测多标签计数
    "rs_dense": RuleSetDef(
        rules_set_id="rs_dense",
        name="密标赛制",
        main_size=6,
        side_size=2,
        same_name_limit=2,
        main_category_caps={"red": 2, "blue": 3, "green": 3, "neutral": 3},
        conditions=(
            ConditionRule("red", "green", 1),
            ConditionRule("green", "blue", 2),
        ),
    ),
    # 公开赛制：宽松、无条件规则
    "rs_open": RuleSetDef(
        rules_set_id="rs_open",
        name="公开赛制",
        main_size=5,
        side_size=2,
        same_name_limit=4,
        main_category_caps={"red": 4, "blue": 4, "green": 4, "neutral": 4},
    ),
}


def get_leader(leader_id: str) -> LeaderDef:
    return LEADERS[leader_id]


def get_rule_set(rules_set_id: str) -> RuleSetDef:
    return RULE_SETS[rules_set_id]
