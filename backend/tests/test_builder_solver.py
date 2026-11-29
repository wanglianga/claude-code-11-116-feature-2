"""修复求解器单元测试：题面例子、锁定无解、跨区计数、零稀有度、两路同解。

实例使用合成副本（与题面 R/B/G 例子同构），不依赖数据库。
"""
import time

from app.builder_rules import CopySnap, validate
from app.builder_solver import (
    solve,
    solve_branch_bound,
    solve_by_name_dp,
)
from app.collection import (
    ZONE_COLLECTION,
    ZONE_MAIN,
    ZONE_SIDE,
    LeaderDef,
    RuleSetDef,
)


def _c(seq, name, cats, rarity, zone, locked=False):
    return CopySnap(seq=seq, name=name, categories=cats, rarity=rarity,
                    zone=zone, locked=locked)


def _leader():
    return LeaderDef("l", "测试领队", frozenset({"red", "blue", "green"}), "")


def _rules(red_cap=1):
    return RuleSetDef(
        "r", "测试赛制", main_size=4, side_size=1, same_name_limit=3,
        main_category_caps={"red": red_cap, "blue": 9, "green": 9,
                            "neutral": 9},
        conditions=(),
    )


def _example_copies():
    """题面：主 R1,R2,B1,B2；备 G1；收藏 B3(r1)、G2(r3)。R1 锁主、G1 锁备。"""
    return [
        _c(1, "R", ("red",), 0, ZONE_MAIN, locked=True),
        _c(2, "R", ("red",), 0, ZONE_MAIN),
        _c(3, "B", ("blue",), 0, ZONE_MAIN),
        _c(4, "B", ("blue",), 0, ZONE_MAIN),
        _c(5, "B", ("blue",), 1, ZONE_COLLECTION),
        _c(6, "G", ("green",), 0, ZONE_SIDE, locked=True),
        _c(7, "G", ("green",), 3, ZONE_COLLECTION),
    ]


def test_problem_example_exact_outcome():
    res = solve(_example_copies(), _leader(), _rules(), budget_ms=5000)
    assert res.status == "optimal"
    # R2 放回收藏、B3(seq5) 补入主牌
    assert res.assignment[2] == ZONE_COLLECTION
    assert res.assignment[5] == ZONE_MAIN
    # 锁定的 R1/G1 不动，其余原位
    assert res.assignment[1] == ZONE_MAIN
    assert res.assignment[6] == ZONE_SIDE
    assert res.assignment[3] == ZONE_MAIN and res.assignment[4] == ZONE_MAIN
    # 改动 2、新增稀有度 1
    assert res.total_changes == 2
    assert res.added_rarity_sum == 1
    # 结果合法
    snaps = [
        CopySnap(c.seq, c.name, c.categories, c.rarity,
                 res.assignment[c.seq], c.locked)
        for c in _example_copies()
    ]
    assert not validate(snaps, _leader(), _rules())


def test_two_routes_return_identical_optimum():
    copies = _example_copies()
    deadline = time.monotonic() + 5
    dp, _, dp_ok = solve_by_name_dp(copies, _leader(), _rules(), deadline)
    bb, _, bb_ok, greedy = solve_branch_bound(
        copies, _leader(), _rules(), deadline
    )
    assert dp_ok and bb_ok
    assert dp == bb
    assert greedy is not None  # 贪心初始候选存在


def test_locked_conflict_proves_infeasible():
    copies = _example_copies()
    # 再锁 R2：两张红牌锁死在主牌，红类上限 1，无法修复
    copies[1] = CopySnap(2, "R", ("red",), 0, ZONE_MAIN, locked=True)
    res = solve(copies, _leader(), _rules(), 5000)
    assert res.status == "infeasible"
    assert res.assignment is None
    assert res.proven_optimal is True


def test_cross_zone_counts_single_change():
    """主转备/备转主各只计 1 次；最优解优先跨区互换而非移出+补入。"""
    copies = [
        _c(1, "R", ("red",), 0, ZONE_MAIN),
        _c(2, "B", ("blue",), 0, ZONE_MAIN),
        _c(3, "B", ("blue",), 0, ZONE_MAIN),
        _c(4, "B", ("blue",), 0, ZONE_MAIN),
        _c(5, "B", ("blue",), 1, ZONE_COLLECTION),
        _c(6, "G", ("green",), 0, ZONE_SIDE),
        _c(7, "G", ("green",), 3, ZONE_COLLECTION),
    ]
    # 主牌禁红：R1 与备牌 G1 互换主备即可，2 次改动、0 新入稀有度
    res = solve(copies, _leader(), _rules(red_cap=0), 5000)
    assert res.status == "optimal"
    assert res.assignment[1] == ZONE_SIDE
    assert res.assignment[6] == ZONE_MAIN
    assert res.total_changes == 2
    assert res.added_rarity_sum == 0


def test_zero_rarity_still_counts_as_change():
    copies = _example_copies()
    copies[4] = CopySnap(5, "B", ("blue",), 0, ZONE_COLLECTION, locked=False)
    res = solve(copies, _leader(), _rules(), 5000)
    assert res.status == "optimal"
    # 稀有度为 0，但实际改动次数仍保留（R2 移出 + B3 补入 = 2）
    assert res.total_changes == 2
    assert res.added_rarity_sum == 0


def test_add_and_remove_never_cancel_out():
    """新增与移出不抵消：即便补入牌稀有度为 0，移出 1 张+补入 1 张仍是 2 次改动。"""
    copies = _example_copies()
    copies[4] = CopySnap(5, "B", ("blue",), 0, ZONE_COLLECTION, locked=False)
    res = solve(copies, _leader(), _rules(), 5000)
    moved_out = sum(
        1 for c in copies
        if c.zone != ZONE_COLLECTION and res.assignment[c.seq] == ZONE_COLLECTION
    )
    added = sum(
        1 for c in copies
        if c.zone == ZONE_COLLECTION
        and res.assignment[c.seq] in (ZONE_MAIN, ZONE_SIDE)
    )
    assert moved_out == 1 and added == 1
    assert res.total_changes == moved_out + added  # 不抵消


def test_tie_break_by_copy_seq_vector_is_unique():
    """两张同稀有度可补副本并列时，按副本号目标区序列裁决出唯一解。"""
    copies = [
        _c(1, "R", ("red",), 0, ZONE_MAIN, locked=True),
        _c(2, "R", ("red",), 0, ZONE_MAIN),
        _c(3, "B", ("blue",), 0, ZONE_MAIN),
        _c(4, "B", ("blue",), 0, ZONE_MAIN),
        # seq5、seq8 都是稀有度 0 的蓝色收藏副本，补入代价完全相同
        _c(5, "B", ("blue",), 0, ZONE_COLLECTION),
        _c(6, "G", ("green",), 0, ZONE_SIDE, locked=True),
        _c(7, "G", ("green",), 3, ZONE_COLLECTION),
        _c(8, "B2", ("blue",), 0, ZONE_COLLECTION),
    ]
    res = solve(copies, _leader(), _rules(), 5000)
    assert res.status == "optimal"
    # 两次求解必须严格同一分配（字典序裁决稳定）
    res2 = solve(copies, _leader(), _rules(), 5000)
    assert res.assignment == res2.assignment


def test_explanation_has_four_ordered_steps():
    res = solve(_example_copies(), _leader(), _rules(), 5000)
    steps = [s["step"] for s in res.explanation]
    assert steps == ["move_out", "cross_zone", "add_in", "final_check"]
    final = res.explanation[-1]
    assert final["legal"] is True
    assert final["conflicts"] == []
    add_step = next(s for s in res.explanation if s["step"] == "add_in")
    assert add_step["rarity_sum"] == 1
    assert [i["seq"] for i in add_step["items"]] == [5]


def test_budget_exhausted_never_claims_infeasible():
    """预算结束：只能标候选与未证最优，不能把未跑完的搜索断言成无解。

    小题面实例节点太少（首个检查点前就跑完），这里用 26 张真实收藏的乱稿，
    budget=0 必然在检查点处中断。
    """
    from app.collection import build_seed_copies, get_leader, get_rule_set

    seed = build_seed_copies()
    rules = get_rule_set("rs_dense")
    leader = get_leader("leader_red_feather")
    copies = []
    main_need, side_need = rules.main_size, rules.side_size
    for c in seed:
        if main_need > 0:
            zone, main_need = ZONE_MAIN, main_need - 1
        elif side_need > 0:
            zone, side_need = ZONE_SIDE, side_need - 1
        else:
            zone = ZONE_COLLECTION
        copies.append(CopySnap(c.seq, c.name, c.categories, c.rarity,
                               zone, False, c.battle_card_id))
    res = solve(copies, leader, rules, budget_ms=0)
    assert res.proven_optimal is False
    assert res.status in ("candidate", "budget_exhausted")
    # 同一实例给足预算必须能定论（最优或已证无解）
    full = solve(copies, leader, rules, budget_ms=5000)
    assert full.proven_optimal is True
    assert full.status in ("optimal", "infeasible")
