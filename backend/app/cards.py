"""自带的完整小牌库（虚构卡牌，无收费/交易）。

卡牌分两类：
- unit 单位：cost 费用、attack 攻击、health 血量，guard=True 为守卫
- spell 法术：cost 费用、damage 直接伤害，可指向敌方单位或敌方主角

每位玩家使用同一份 20 张的套牌配方，开局洗牌后实体独立。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CardDef:
    card_id: str
    name: str
    kind: str  # unit | spell
    cost: int
    attack: int = 0
    health: int = 0
    guard: bool = False
    damage: int = 0
    text: str = ""


CARD_LIBRARY: dict[str, CardDef] = {
    # ---------- 单位 ----------
    "recruit": CardDef("recruit", "新兵", "unit", cost=1, attack=1, health=1,
                       text="费用1，1/1。"),
    "spearman": CardDef("spearman", "长矛兵", "unit", cost=1, attack=2, health=1,
                        text="费用1，2/1。"),
    "wolf": CardDef("wolf", "野狼", "unit", cost=2, attack=2, health=2,
                    text="费用2，2/2。"),
    "guard_trainee": CardDef("guard_trainee", "见习守卫", "unit", cost=2,
                             attack=1, health=3, guard=True,
                             text="费用2，1/3，守卫。"),
    "knight": CardDef("knight", "骑士", "unit", cost=3, attack=4, health=3,
                      text="费用3，4/3。"),
    "shield_guard": CardDef("shield_guard", "盾卫", "unit", cost=3,
                            attack=2, health=5, guard=True,
                            text="费用3，2/5，守卫。"),
    "giant": CardDef("giant", "巨人", "unit", cost=4, attack=5, health=5,
                     text="费用4，5/5。"),
    # ---------- 法术 ----------
    "spark": CardDef("spark", "火花", "spell", cost=1, damage=1,
                     text="费用1，造成1点伤害。"),
    "firebolt": CardDef("firebolt", "火焰矢", "spell", cost=2, damage=2,
                        text="费用2，造成2点伤害。"),
    "lightning": CardDef("lightning", "闪电", "spell", cost=3, damage=3,
                         text="费用3，造成3点伤害。"),
    "meteor": CardDef("meteor", "陨石", "spell", cost=4, damage=4,
                      text="费用4，造成4点伤害。"),
}

# 每位玩家的套牌配方（共 20 张）
DECK_RECIPE: list[str] = [
    "recruit", "recruit", "recruit",
    "spearman", "spearman",
    "wolf", "wolf",
    "guard_trainee", "guard_trainee",
    "knight", "knight",
    "shield_guard", "shield_guard",
    "giant",
    "spark", "spark",
    "firebolt", "firebolt",
    "lightning",
    "meteor",
]
assert len(DECK_RECIPE) == 20
assert all(cid in CARD_LIBRARY for cid in DECK_RECIPE)


def get_card(card_id: str) -> CardDef:
    return CARD_LIBRARY[card_id]
