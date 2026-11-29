"""构筑规则校验：纯函数，作用于副本快照与目标分区，不接触数据库。

规则口径（对题）：
- 主牌张数/备牌张数为精确张数（空位不算卡）。
- 主备合计同名上限：同名副本在主牌与备牌中的张数之和受限。
- 主牌各类别上限：多标签牌对所有所属类别分别计数。
- 领队允许类别同时限制主备两区；双标签牌必须全部类别都被允许，不能任选其一。
- 条件规则“主牌含 A 类时至少有 k 张 B 类”：A/B 都按多标签分别计数。
每条冲突都带 related_seqs，供前端“从某条冲突定位相关副本”。
"""
from __future__ import annotations

from dataclasses import dataclass

from .collection import (
    ALL_CATEGORIES,
    CATEGORY_LABELS,
    ZONE_MAIN,
    ZONE_SIDE,
    LeaderDef,
    RuleSetDef,
)


@dataclass(frozen=True)
class CopySnap:
    seq: int
    name: str
    categories: tuple[str, ...]
    rarity: int
    zone: str
    locked: bool
    battle_card_id: str = ""


@dataclass(frozen=True)
class Conflict:
    code: str
    message: str
    related_seqs: tuple[int, ...]
    # 便于前端分组展示的附加维度
    category: str | None = None
    name: str | None = None


def is_allowed_by_leader(categories: tuple[str, ...], leader: LeaderDef) -> bool:
    """双标签牌必须所有类别都在领队允许集合内。"""
    return all(cat in leader.allowed_categories for cat in categories)


def _label(cat: str) -> str:
    return CATEGORY_LABELS.get(cat, cat)


def validate(
    copies: list[CopySnap],
    leader: LeaderDef,
    rules: RuleSetDef,
    *,
    zones: dict[int, str] | None = None,
) -> list[Conflict]:
    """校验一份完整分区。zones 给定时覆盖副本自身 zone（用于校验候选分配）。"""
    def zone_of(c: CopySnap) -> str:
        return zones[c.seq] if zones is not None else c.zone

    main = [c for c in copies if zone_of(c) == ZONE_MAIN]
    side = [c for c in copies if zone_of(c) == ZONE_SIDE]
    deck = main + side
    conflicts: list[Conflict] = []

    # 1) 精确张数
    if len(main) != rules.main_size:
        conflicts.append(Conflict(
            "main_size",
            f"主牌须恰好 {rules.main_size} 张，当前 {len(main)} 张",
            tuple(c.seq for c in main),
        ))
    if len(side) != rules.side_size:
        conflicts.append(Conflict(
            "side_size",
            f"备牌须恰好 {rules.side_size} 张，当前 {len(side)} 张",
            tuple(c.seq for c in side),
        ))

    # 2) 领队允许类别（主备两区，多标签全部类别都要允许）
    disallowed = [c for c in deck if not is_allowed_by_leader(c.categories, leader)]
    if disallowed:
        conflicts.append(Conflict(
            "leader_category",
            f"领队「{leader.name}」不允许这些副本的某个类别（双标签须全部允许）",
            tuple(c.seq for c in disallowed),
        ))

    # 3) 主备合计同名上限
    name_counts: dict[str, list[CopySnap]] = {}
    for c in deck:
        name_counts.setdefault(c.name, []).append(c)
    for name, group in name_counts.items():
        if len(group) > rules.same_name_limit:
            conflicts.append(Conflict(
                "same_name_limit",
                f"「{name}」主备合计 {len(group)} 张，超过同名上限 "
                f"{rules.same_name_limit} 张",
                tuple(c.seq for c in group),
                name=name,
            ))

    # 4) 主牌各类别上限（多标签对每个所属类别分别计数）
    main_cat_counts = {cat: 0 for cat in ALL_CATEGORIES}
    cat_members: dict[str, list[CopySnap]] = {cat: [] for cat in ALL_CATEGORIES}
    for c in main:
        for cat in c.categories:
            main_cat_counts[cat] += 1
            cat_members[cat].append(c)
    for cat, cap in rules.main_category_caps.items():
        if main_cat_counts[cat] > cap:
            conflicts.append(Conflict(
                "main_category_cap",
                f"主牌{_label(cat)}类计数 {main_cat_counts[cat]}（多标签分别计数），"
                f"超过上限 {cap}",
                tuple(c.seq for c in cat_members[cat]),
                category=cat,
            ))

    # 5) 条件规则：主牌含 A 类时至少 k 张 B 类
    for cond in rules.conditions:
        if main_cat_counts[cond.if_category] > 0:
            have = main_cat_counts[cond.then_category]
            if have < cond.k:
                # 定位：触发规则的 A 类副本 + 当前计入 B 类的副本（可能为空）
                related = tuple(
                    c.seq
                    for c in cat_members[cond.if_category]
                    + cat_members[cond.then_category]
                )
                conflicts.append(Conflict(
                    "condition_rule",
                    f"主牌含{_label(cond.if_category)}类时，至少要有 "
                    f"{cond.k} 张{_label(cond.then_category)}类，当前 {have} 张",
                    related,
                    category=cond.then_category,
                ))

    return conflicts


def is_legal(copies: list[CopySnap], leader: LeaderDef,
             rules: RuleSetDef, *, zones: dict[int, str] | None = None) -> bool:
    return not validate(copies, leader, rules, zones=zones)
