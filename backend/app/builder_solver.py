"""最小改动修复求解器（纯函数，不接触数据库）。

两路独立搜索，必须得到同一最优完整分配：
1. 按牌名分组动态规划 ``solve_by_name_dp``：合并相同 (主牌数, 备牌数, 类别计数)
   的状态，每个状态只保留按 (改动数, 新入稀有度, 副本号目标区序列) 最优的部分解。
2. 从当前牌组出发的带下界分支限界 ``solve_branch_bound``：先取贴近原组的贪心初始
   候选，再按组 DFS，用计数容量/锁定硬约束/类别上限做剪枝，越早找到好方案剪得越狠。

目标序（对题）：
- 先最小化总改动（原区 != 目标区计 1 次；主转备只计 1；空位不算卡）；
- 再最小化“本次从收藏区加入主备牌”的新副本稀有度总和（稀有度为 0 也保留改动次数，
  新增与移出不抵消）；
- 最后按副本号排序的目标区序列（区序 收藏<主牌<备牌）裁决并列，保证最优解唯一。

副本身份与锁定不按牌名归并丢失：DP 合并的只是计数维度，值里始终保留逐副本目标区，
锁定副本的目标区被强制为当前区。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from itertools import product

from .builder_rules import validate
from .collection import (
    ALL_CATEGORIES,
    CATEGORY_LABELS,
    ZONE_COLLECTION,
    ZONE_MAIN,
    ZONE_SIDE,
    ZONE_RANK,
    LeaderDef,
    RuleSetDef,
)
from .builder_rules import CopySnap

# 单副本可选目标区
_ZONES = (ZONE_COLLECTION, ZONE_MAIN, ZONE_SIDE)


@dataclass
class SolveResult:
    status: str  # optimal | candidate | infeasible | budget_exhausted
    assignment: dict[int, str] | None
    total_changes: int
    added_rarity_sum: int
    proven_optimal: bool
    elapsed_ms: int
    dp_completed: bool
    bb_completed: bool
    node_count: int
    explanation: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class _Partial:
    """DP/分支限界共用的部分解值。"""

    changes: int
    rarity: int
    # 已处理副本（按副本号前缀）的目标区 rank 序列
    vector: tuple[int, ...]
    assignment: dict[int, str]


def _group_copies(copies: list[CopySnap]) -> list[list[CopySnap]]:
    """按牌名分组；组间按组内最小副本号排序，组内按副本号排序。

    收藏发号保证同名副本号连续成块（collection.py 有断言），因此处理完前 g 组后，
    已处理副本恰好是全局副本号 1..m 的前缀，vector 前缀比较才与全序列字典序一致。
    """
    groups_map: dict[str, list[CopySnap]] = {}
    for c in sorted(copies, key=lambda c: c.seq):
        groups_map.setdefault(c.name, []).append(c)
    groups = [sorted(g, key=lambda c: c.seq) for g in groups_map.values()]
    groups.sort(key=lambda g: min(c.seq for c in g))
    covered = [c.seq for g in groups for c in g]
    assert covered == sorted(covered), "副本号处理顺序必须有序"
    return groups


def _options_for(copy: CopySnap) -> tuple[str, ...]:
    """锁定副本只能留当前区；其余副本三区任选。"""
    if copy.locked:
        return (copy.zone,)
    return _ZONES


def _is_leader_ok(copy: CopySnap, leader: LeaderDef) -> bool:
    return all(cat in leader.allowed_categories for cat in copy.categories)


def _enumerate_group(group: list[CopySnap]):
    """枚举一组同名副本的全部合法目标区组合（含锁定约束）。"""
    option_lists = [_options_for(c) for c in group]
    for combo in product(*option_lists):
        yield list(zip(group, combo))


# ============================================================ 路一：按牌名 DP

def solve_by_name_dp(
    copies: list[CopySnap],
    leader: LeaderDef,
    rules: RuleSetDef,
    deadline: float,
) -> tuple[dict[int, str] | None, int, bool]:
    """返回 (assignment, node_count, completed)。completed=False 表示预算耗尽未跑完。"""
    groups = _group_copies(copies)
    cat_index = {cat: i for i, cat in enumerate(ALL_CATEGORIES)}
    caps = rules.main_category_caps

    # 状态键：(主牌数, 备牌数, 四类主牌计数)；值：最优部分解
    StateKey = tuple
    states: dict[StateKey, _Partial] = {
        (0, 0, (0,) * len(ALL_CATEGORIES)): _Partial(0, 0, (), {})
    }
    node_count = 0
    completed = True

    for group in groups:
        new_states: dict[StateKey, _Partial] = {}
        for key, partial in states.items():
            main_n, side_n, cats = key
            for placement in _enumerate_group(group):
                node_count += 1
                if node_count % 256 == 0 and time.monotonic() >= deadline:
                    return None, node_count, False

                add_main = add_side = 0
                cat_delta = [0] * len(ALL_CATEGORIES)
                changes = partial.changes
                rarity = partial.rarity
                vector = list(partial.vector)
                assignment = dict(partial.assignment)
                feasible = True

                for copy, target in placement:
                    assignment[copy.seq] = target
                    vector.append(ZONE_RANK[target])
                    if target != copy.zone:
                        changes += 1
                        if copy.zone == ZONE_COLLECTION and target in (
                            ZONE_MAIN,
                            ZONE_SIDE,
                        ):
                            rarity += copy.rarity
                    if target in (ZONE_MAIN, ZONE_SIDE):
                        if not _is_leader_ok(copy, leader):
                            feasible = False  # 领队不允许（双标签须全部允许）
                    if target == ZONE_MAIN:
                        add_main += 1
                        for cat in copy.categories:
                            cat_delta[cat_index[cat]] += 1
                    elif target == ZONE_SIDE:
                        add_side += 1

                if not feasible:
                    continue
                new_main = main_n + add_main
                new_side = side_n + add_side
                if new_main > rules.main_size or new_side > rules.side_size:
                    continue
                if add_main + add_side > rules.same_name_limit:
                    continue  # 主备合计同名上限
                new_cats = tuple(cats[i] + cat_delta[i] for i in range(len(cats)))
                if any(new_cats[i] > caps.get(ALL_CATEGORIES[i], 10**9)
                       for i in range(len(ALL_CATEGORIES))):
                    continue  # 主牌类别上限（计数单调，超限即弃）

                new_key = (new_main, new_side, new_cats)
                candidate = _Partial(
                    changes, rarity, tuple(vector), assignment
                )
                old = new_states.get(new_key)
                if old is None or (candidate.changes, candidate.rarity,
                                   candidate.vector) < (
                    old.changes, old.rarity, old.vector
                ):
                    new_states[new_key] = candidate
        states = new_states
        if not states:
            break

    target_key = (
        rules.main_size,
        rules.side_size,
    )
    best: _Partial | None = None
    for (main_n, side_n, cats), partial in states.items():
        if (main_n, side_n) != target_key:
            continue
        # 条件规则在最终主牌类别计数上判定
        ok = True
        for cond in rules.conditions:
            if cats[cat_index[cond.if_category]] > 0:
                if cats[cat_index[cond.then_category]] < cond.k:
                    ok = False
                    break
        if not ok:
            continue
        if best is None or (partial.changes, partial.rarity, partial.vector) < (
            best.changes,
            best.rarity,
            best.vector,
        ):
            best = partial
    return (dict(best.assignment) if best else None), node_count, completed


# ============================================================ 路二：分支限界

def solve_branch_bound(
    copies: list[CopySnap],
    leader: LeaderDef,
    rules: RuleSetDef,
    deadline: float,
) -> tuple[dict[int, str] | None, int, bool, dict[int, str] | None]:
    """返回 (最优 assignment, node_count, completed, 初始贪心候选)。"""
    groups = _group_copies(copies)
    cat_index = {cat: i for i, cat in enumerate(ALL_CATEGORIES)}
    caps = rules.main_category_caps
    node_count = 0
    timed_out = False

    # 每组锁定副本对未来计数的硬贡献，用于容量下界
    locked_main: list[int] = [0] * (len(groups) + 1)
    locked_side: list[int] = [0] * (len(groups) + 1)
    locked_cats: list[list[int]] = [[0] * len(ALL_CATEGORIES)
                                    for _ in range(len(groups) + 1)]
    for gi, group in enumerate(groups):
        for c in group:
            if c.locked and c.zone == ZONE_MAIN:
                locked_main[gi] += 1
                for cat in c.categories:
                    locked_cats[gi][cat_index[cat]] += 1
            elif c.locked and c.zone == ZONE_SIDE:
                locked_side[gi] += 1
    suffix_locked_main = [0] * (len(groups) + 1)
    suffix_locked_side = [0] * (len(groups) + 1)
    suffix_locked_cats = [[0] * len(ALL_CATEGORIES)
                          for _ in range(len(groups) + 1)]
    for gi in range(len(groups) - 1, -1, -1):
        suffix_locked_main[gi] = suffix_locked_main[gi + 1] + locked_main[gi]
        suffix_locked_side[gi] = suffix_locked_side[gi + 1] + locked_side[gi]
        for i in range(len(ALL_CATEGORIES)):
            suffix_locked_cats[gi][i] = (
                suffix_locked_cats[gi + 1][i] + locked_cats[gi][i]
            )

    # 未来可用（非锁定且领队允许）副本的后缀统计：
    # 只有这类副本能被放进主/备槽位，据此收紧“槽位填不满”与条件规则下界
    suffix_free_allowed = [0] * (len(groups) + 1)
    suffix_free_allowed_cat = [[0] * len(ALL_CATEGORIES)
                               for _ in range(len(groups) + 1)]
    for gi in range(len(groups) - 1, -1, -1):
        suffix_free_allowed[gi] = suffix_free_allowed[gi + 1]
        for i in range(len(ALL_CATEGORIES)):
            suffix_free_allowed_cat[gi][i] = suffix_free_allowed_cat[gi + 1][i]
        for c in groups[gi]:
            if c.locked or not _is_leader_ok(c, leader):
                continue
            suffix_free_allowed[gi] += 1
            for cat in c.categories:
                suffix_free_allowed_cat[gi][cat_index[cat]] += 1

    # 记忆化支配：同 (组, 主数, 备数, 类别计数) 下只保留 (改动, 稀有度, 区序列) 更优者
    memo: dict[tuple, tuple[int, int, tuple[int, ...]]] = {}

    # ---------------- 贪心初始候选：贴近原组，先保当前区，再补/移 -------------
    incumbent = _greedy_incumbent(copies, leader, rules)
    # 贪心可能保留违反领队允许类别的锁定副本；任何现任解都必须通过完整校验
    if incumbent is not None and not _assignment_legal(
        copies, leader, rules, incumbent
    ):
        incumbent = None

    best = incumbent
    best_value: tuple[int, int, tuple[int, ...]] | None = None
    if best is not None:
        best_value = _value_of(best, copies, groups)

    def dfs(gi: int, main_n: int, side_n: int, cats: tuple[int, ...],
            changes: int, rarity: int, vector: tuple[int, ...],
            assignment: dict[int, str]) -> None:
        nonlocal node_count, timed_out, best, best_value
        if timed_out:
            return
        node_count += 1
        if node_count % 256 == 0 and time.monotonic() >= deadline:
            timed_out = True
            return

        # 下界 1：改动与稀有度只增不减，劣于现任最优即剪
        if best_value is not None:
            if changes > best_value[0]:
                return
            if changes == best_value[0] and rarity > best_value[1]:
                return

        # 下界 2：容量可行性（含未处理组的锁定硬贡献）
        fut_main_lock = suffix_locked_main[gi]
        fut_side_lock = suffix_locked_side[gi]
        if main_n + fut_main_lock > rules.main_size:
            return
        if side_n + fut_side_lock > rules.side_size:
            return
        for i, cat in enumerate(ALL_CATEGORIES):
            if cats[i] + suffix_locked_cats[gi][i] > caps.get(cat, 10**9):
                return
        # 槽位只能由“非锁定且领队允许”的未来副本填充
        need_main = rules.main_size - main_n - fut_main_lock
        need_side = rules.side_size - side_n - fut_side_lock
        if need_main < 0 or need_side < 0:
            return
        if need_main + need_side > suffix_free_allowed[gi]:
            return
        # 条件规则下界：触发（当前或未来锁定主牌含 A 类）后，B 类最大可达数仍不足 k
        for cond in rules.conditions:
            triggered = (
                cats[cat_index[cond.if_category]] > 0
                or suffix_locked_cats[gi][cat_index[cond.if_category]] > 0
            )
            if triggered:
                max_then = (
                    cats[cat_index[cond.then_category]]
                    + suffix_locked_cats[gi][cat_index[cond.then_category]]
                    + suffix_free_allowed_cat[gi][cat_index[cond.then_category]]
                )
                if max_then < cond.k:
                    return

        # 下界 3：同计数状态的记忆化支配（目标量只增不减，劣者整枝剪掉）
        memo_key = (gi, main_n, side_n, cats)
        cur_value = (changes, rarity, vector)
        seen = memo.get(memo_key)
        if seen is not None and seen <= cur_value:
            return
        memo[memo_key] = cur_value

        if gi == len(groups):
            if main_n != rules.main_size or side_n != rules.side_size:
                return
            for cond in rules.conditions:
                if cats[cat_index[cond.if_category]] > 0 and cats[
                    cat_index[cond.then_category]
                ] < cond.k:
                    return
            # 防御性复核：完整校验（含领队允许、同名上限等全部规则）
            if not _assignment_legal(copies, leader, rules, assignment):
                return
            value = (changes, rarity, vector)
            if best_value is None or value < best_value:
                best_value = value
                best = dict(assignment)
            return

        group = groups[gi]
        combos = list(_enumerate_group(group))
        # 贴近原组的组合先试：按 (增量改动, 增量稀有度) 排序，越早拿到好现任解
        def combo_key(placement):
            dch = drar = 0
            for copy, target in placement:
                if target != copy.zone:
                    dch += 1
                    if copy.zone == ZONE_COLLECTION and target in (
                        ZONE_MAIN,
                        ZONE_SIDE,
                    ):
                        drar += copy.rarity
            return dch, drar

        combos.sort(key=combo_key)
        for placement in combos:
            add_main = add_side = 0
            cat_delta = [0] * len(ALL_CATEGORIES)
            dch = drar = 0
            nxt_vector = list(vector)
            nxt_assign = dict(assignment)
            leader_ok = True
            for copy, target in placement:
                nxt_assign[copy.seq] = target
                nxt_vector.append(ZONE_RANK[target])
                if target != copy.zone:
                    dch += 1
                    if copy.zone == ZONE_COLLECTION and target in (
                        ZONE_MAIN,
                        ZONE_SIDE,
                    ):
                        drar += copy.rarity
                if target in (ZONE_MAIN, ZONE_SIDE) and not _is_leader_ok(
                    copy, leader
                ):
                    leader_ok = False
                if target == ZONE_MAIN:
                    add_main += 1
                    for cat in copy.categories:
                        cat_delta[cat_index[cat]] += 1
                elif target == ZONE_SIDE:
                    add_side += 1
            if not leader_ok:
                continue
            new_main = main_n + add_main
            new_side = side_n + add_side
            if new_main > rules.main_size or new_side > rules.side_size:
                continue
            if add_main + add_side > rules.same_name_limit:
                continue
            new_cats = tuple(cats[i] + cat_delta[i]
                             for i in range(len(ALL_CATEGORIES)))
            if any(new_cats[i] > caps.get(ALL_CATEGORIES[i], 10**9)
                   for i in range(len(ALL_CATEGORIES))):
                continue
            dfs(
                gi + 1,
                new_main,
                new_side,
                new_cats,
                changes + dch,
                rarity + drar,
                tuple(nxt_vector),
                nxt_assign,
            )

    dfs(0, 0, 0, (0,) * len(ALL_CATEGORIES), 0, 0, (), {})
    completed = not timed_out
    greedy = dict(incumbent) if incumbent is not None else None
    return best, node_count, completed, greedy


def _greedy_incumbent(
    copies: list[CopySnap], leader: LeaderDef, rules: RuleSetDef
) -> dict[int, str] | None:
    """构造一个贴近原组的完整可行候选；失败返回 None（不宣称无解）。"""
    assignment = {c.seq: c.zone for c in copies}
    by_seq = {c.seq: c for c in copies}

    # 锁定副本不可动；先把违反领队允许类别的非锁定副本移回收藏
    for c in copies:
        if c.locked:
            continue
        if assignment[c.seq] in (ZONE_MAIN, ZONE_SIDE) and not _is_leader_ok(
            c, leader
        ):
            assignment[c.seq] = ZONE_COLLECTION

    def counts() -> tuple[int, int, dict[str, int], dict[str, int]]:
        main_n = side_n = 0
        cat_counts = {cat: 0 for cat in ALL_CATEGORIES}
        name_counts: dict[str, int] = {}
        for c in copies:
            z = assignment[c.seq]
            if z == ZONE_MAIN:
                main_n += 1
                for cat in c.categories:
                    cat_counts[cat] += 1
            if z in (ZONE_MAIN, ZONE_SIDE):
                name_counts[c.name] = name_counts.get(c.name, 0) + 1
            if z == ZONE_SIDE:
                side_n += 1
        return main_n, side_n, cat_counts, name_counts

    # 超出类别上限/同名上限的非锁定主牌移回收藏
    for _ in range(len(copies) * 2):
        main_n, side_n, cat_counts, name_counts = counts()
        violated = False
        for c in sorted(copies, key=lambda c: (-c.rarity, c.seq)):
            if c.locked or assignment[c.seq] != ZONE_MAIN:
                continue
            over_cap = any(
                cat_counts[cat] > rules.main_category_caps.get(cat, 10**9)
                for cat in c.categories
            )
            over_name = name_counts.get(c.name, 0) > rules.same_name_limit
            if over_cap or over_name:
                assignment[c.seq] = ZONE_COLLECTION
                violated = True
                break
        if not violated:
            break

    # 条件规则：缺 B 类时，优先把收藏中带 B 标签、领队允许的非锁定副本补进主牌
    for cond in rules.conditions:
        for _ in range(cond.k + 1):
            main_n, side_n, cat_counts, _ = counts()
            if cat_counts[cond.if_category] == 0 or cat_counts[
                cond.then_category
            ] >= cond.k:
                break
            if main_n >= rules.main_size:
                break
            pool = [
                c
                for c in copies
                if assignment[c.seq] == ZONE_COLLECTION
                and not c.locked
                and cond.then_category in c.categories
                and _is_leader_ok(c, leader)
            ]
            if not pool:
                break
            pick = sorted(pool, key=lambda c: (c.rarity, c.seq))[0]
            assignment[pick.seq] = ZONE_MAIN

    # 补足/削减精确张数：先收藏补主、再补备；超出则移非锁定、稀有度高者先走
    def fill(target_zone: str, target_size: int) -> bool:
        for _ in range(len(copies) + 1):
            main_n, side_n, cat_counts, name_counts = counts()
            cur = main_n if target_zone == ZONE_MAIN else side_n
            if cur == target_size:
                return True
            if cur > target_size:
                movable = [
                    c
                    for c in copies
                    if assignment[c.seq] == target_zone and not c.locked
                ]
                if not movable:
                    return False
                victim = sorted(movable, key=lambda c: (-c.rarity, c.seq))[0]
                assignment[victim.seq] = ZONE_COLLECTION
            else:
                pool = [
                    c
                    for c in copies
                    if assignment[c.seq] == ZONE_COLLECTION
                    and not c.locked
                    and _is_leader_ok(c, leader)
                    and name_counts.get(c.name, 0) < rules.same_name_limit
                ]
                if target_zone == ZONE_MAIN:
                    # 补主牌不得突破任何类别上限（多标签逐类检查）
                    pool = [
                        c for c in pool
                        if all(
                            cat_counts[cat] + 1
                            <= rules.main_category_caps.get(cat, 10**9)
                            for cat in c.categories
                        )
                    ]
                    # 条件规则未满足时，优先补 then 类别牌
                    urgent = [
                        cat for cond in rules.conditions
                        if cat_counts[cond.if_category] > 0
                        and cat_counts[cond.then_category] < cond.k
                        for cat in (cond.then_category,)
                    ]
                    if urgent:
                        helpful = [
                            c for c in pool
                            if any(cat in c.categories for cat in urgent)
                        ]
                        if helpful:
                            pool = helpful
                if not pool:
                    return False
                pick = sorted(pool, key=lambda c: (c.rarity, c.seq))[0]
                assignment[pick.seq] = target_zone
        return False

    if not fill(ZONE_MAIN, rules.main_size):
        return None
    if not fill(ZONE_SIDE, rules.side_size):
        return None

    # 条件规则复核（补位可能改变类别构成）
    main_n, side_n, cat_counts, _ = counts()
    for cond in rules.conditions:
        if cat_counts[cond.if_category] > 0 and cat_counts[
            cond.then_category
        ] < cond.k:
            return None
    if any(
        cat_counts[cat] > rules.main_category_caps.get(cat, 10**9)
        for cat in ALL_CATEGORIES
    ):
        return None
    return assignment


def _assignment_legal(
    copies: list[CopySnap],
    leader: LeaderDef,
    rules: RuleSetDef,
    assignment: dict[int, str],
) -> bool:
    """在给定目标分配上跑完整规则校验（含锁定/领队/同名/类别/条件）。"""
    snaps = [
        CopySnap(
            seq=c.seq, name=c.name, categories=c.categories, rarity=c.rarity,
            zone=assignment[c.seq], locked=c.locked,
            battle_card_id=c.battle_card_id,
        )
        for c in copies
    ]
    if any(c.locked and assignment[c.seq] != c.zone for c in copies):
        return False
    return not validate(snaps, leader, rules)


def _value_of(
    assignment: dict[int, str],
    copies: list[CopySnap],
    groups: list[list[CopySnap]],
) -> tuple[int, int, tuple[int, ...]]:
    changes = rarity = 0
    vector = []
    for c in sorted(copies, key=lambda c: c.seq):
        target = assignment[c.seq]
        vector.append(ZONE_RANK[target])
        if target != c.zone:
            changes += 1
            if c.zone == ZONE_COLLECTION and target in (ZONE_MAIN, ZONE_SIDE):
                rarity += c.rarity
    return changes, rarity, tuple(vector)


# ============================================================ 统一入口

def solve(
    copies: list[CopySnap],
    leader: LeaderDef,
    rules: RuleSetDef,
    budget_ms: int,
) -> SolveResult:
    start = time.monotonic()

    # 快速判无解：锁定在主/备区的副本若不被领队允许，任何重分配都无法修复
    hard_locked_conflict = any(
        c.locked
        and c.zone in (ZONE_MAIN, ZONE_SIDE)
        and not _is_leader_ok(c, leader)
        for c in copies
    )
    if hard_locked_conflict:
        return SolveResult(
            status="infeasible",
            assignment=None,
            total_changes=0,
            added_rarity_sum=0,
            proven_optimal=True,
            elapsed_ms=int((time.monotonic() - start) * 1000),
            dp_completed=True,
            bb_completed=True,
            node_count=0,
            explanation=[],
        )

    # 两路独立搜索，各自享有完整预算，避免一路耗时挤占另一路
    dp_assign, dp_nodes, dp_completed = solve_by_name_dp(
        copies, leader, rules, start + budget_ms / 1000.0
    )
    bb_assign, bb_nodes, bb_completed, greedy = solve_branch_bound(
        copies, leader, rules, start + budget_ms / 1000.0
    )
    elapsed_ms = int((time.monotonic() - start) * 1000)
    total_nodes = dp_nodes + bb_nodes

    both_done = dp_completed and bb_completed
    if both_done:
        # 两路必须得到同一最优完整分配（身份 + 锁定 + 三号目标序）
        if dp_assign != bb_assign:  # pragma: no cover - 防御性不变量
            raise RuntimeError(
                "两路求解结果不一致：DP 与分支限界未收敛到同一最优分配"
            )
        if dp_assign is None:
            return SolveResult(
                status="infeasible",
                assignment=None,
                total_changes=0,
                added_rarity_sum=0,
                proven_optimal=True,
                elapsed_ms=elapsed_ms,
                dp_completed=True,
                bb_completed=True,
                node_count=total_nodes,
                explanation=[],
            )
        assignment = dp_assign
        changes, rarity, _ = _value_of(
            assignment, copies, _group_copies(copies)
        )
        return SolveResult(
            status="optimal",
            assignment=assignment,
            total_changes=changes,
            added_rarity_sum=rarity,
            proven_optimal=True,
            elapsed_ms=elapsed_ms,
            dp_completed=True,
            bb_completed=True,
            node_count=total_nodes,
            explanation=build_explanation(copies, leader, rules, assignment),
        )

    # 预算结束：只能标已有可行候选与“未证最优”，不以局部失败断言无解
    candidate = bb_assign or greedy
    if candidate is None:
        return SolveResult(
            status="budget_exhausted",
            assignment=None,
            total_changes=0,
            added_rarity_sum=0,
            proven_optimal=False,
            elapsed_ms=elapsed_ms,
            dp_completed=dp_completed,
            bb_completed=bb_completed,
            node_count=total_nodes,
            explanation=[],
        )
    changes, rarity, _ = _value_of(candidate, copies, _group_copies(copies))
    return SolveResult(
        status="candidate",
        assignment=candidate,
        total_changes=changes,
        added_rarity_sum=rarity,
        proven_optimal=False,
        elapsed_ms=elapsed_ms,
        dp_completed=dp_completed,
        bb_completed=bb_completed,
        node_count=total_nodes,
        explanation=build_explanation(copies, leader, rules, candidate),
    )


# ============================================================ 分步解释

def build_explanation(
    copies: list[CopySnap],
    leader: LeaderDef,
    rules: RuleSetDef,
    assignment: dict[int, str],
) -> list[dict]:
    """逐步解释：移出 -> 跨区 -> 补入 -> 最终全部规则核验。"""
    by_seq = {c.seq: c for c in copies}
    steps: list[dict] = []

    moved_out = sorted(
        (
            c
            for c in copies
            if c.zone != ZONE_COLLECTION
            and assignment[c.seq] == ZONE_COLLECTION
        ),
        key=lambda c: c.seq,
    )
    cross = sorted(
        (
            c
            for c in copies
            if c.zone in (ZONE_MAIN, ZONE_SIDE)
            and assignment[c.seq] in (ZONE_MAIN, ZONE_SIDE)
            and c.zone != assignment[c.seq]
        ),
        key=lambda c: c.seq,
    )
    added = sorted(
        (
            c
            for c in copies
            if c.zone == ZONE_COLLECTION
            and assignment[c.seq] in (ZONE_MAIN, ZONE_SIDE)
        ),
        key=lambda c: c.seq,
    )

    steps.append({
        "step": "move_out",
        "title": "第 1 步：移回收藏（腾出违规/超额位置）",
        "items": [
            {"seq": c.seq, "name": c.name, "from_zone": c.zone,
             "to_zone": ZONE_COLLECTION, "locked": c.locked}
            for c in moved_out
        ],
    })
    steps.append({
        "step": "cross_zone",
        "title": "第 2 步：主备跨区调整（主转备/备转主各只计 1 次改动）",
        "items": [
            {"seq": c.seq, "name": c.name, "from_zone": c.zone,
             "to_zone": assignment[c.seq], "locked": c.locked}
            for c in cross
        ],
    })
    steps.append({
        "step": "add_in",
        "title": "第 3 步：从收藏补入空位（按最小改动后的最小稀有度挑选）",
        "items": [
            {"seq": c.seq, "name": c.name, "from_zone": ZONE_COLLECTION,
             "to_zone": assignment[c.seq], "rarity": c.rarity,
             "locked": c.locked}
            for c in added
        ],
        "rarity_sum": sum(c.rarity for c in added),
    })

    # 最终规则核验：在目标分配上重跑校验，必须零冲突
    target_snaps = [
        CopySnap(
            seq=c.seq, name=c.name, categories=c.categories, rarity=c.rarity,
            zone=assignment[c.seq], locked=c.locked,
            battle_card_id=c.battle_card_id,
        )
        for c in copies
    ]
    conflicts = validate(target_snaps, leader, rules)
    main_cards = [by_seq[s] for s, z in assignment.items() if z == ZONE_MAIN]
    side_cards = [by_seq[s] for s, z in assignment.items() if z == ZONE_SIDE]
    cat_counts = {cat: 0 for cat in ALL_CATEGORIES}
    for c in main_cards:
        for cat in c.categories:
            cat_counts[cat] += 1
    name_counts: dict[str, int] = {}
    for c in main_cards + side_cards:
        name_counts[c.name] = name_counts.get(c.name, 0) + 1
    steps.append({
        "step": "final_check",
        "title": "第 4 步：最终规则核验",
        "legal": not conflicts,
        "summary": {
            "main_size": len(main_cards),
            "side_size": len(side_cards),
            "main_category_counts": {
                CATEGORY_LABELS[cat]: cat_counts[cat] for cat in ALL_CATEGORIES
            },
            "same_name_counts": name_counts,
            "leader": leader.name,
            "conditions": [
                {
                    "if": CATEGORY_LABELS[cond.if_category],
                    "then": CATEGORY_LABELS[cond.then_category],
                    "k": cond.k,
                }
                for cond in rules.conditions
            ],
        },
        "conflicts": [
            {"code": cf.code, "message": cf.message,
             "related_seqs": list(cf.related_seqs)}
            for cf in conflicts
        ],
    })
    return steps
