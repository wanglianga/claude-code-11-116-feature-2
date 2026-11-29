"""构筑台端到端测试（经 HTTP API + 真实 PostgreSQL）。

覆盖题目点名场景：
- 多标签条件冲突与冲突定位相关副本
- 保存不合法草稿、锁定副本不可移动、锁定致无解
- 求解中领队变化导致旧建议失效、确认旧建议被拒
- 两房间同时出战：并发只允许一个占用，失败不留部分占用
- 同账户不同草稿可引用同一空闲副本；占用后其他草稿可见占用
- 收藏占用与实际发牌一致；开局后改草稿不改变冻结主牌堆，备牌不实例化
- 对局结束释放占用但保留来源
"""
import threading

from sqlalchemy import select

from app.collection import (
    ZONE_COLLECTION,
    ZONE_MAIN,
    ZONE_SIDE,
)
from app.models import CardInstance, CopyOccupancy, FrozenLoadout

RULES = "1.0.0"
LEADER = "leader_red_feather"
RULESET = "rs_standard"

# 一套对红翎队长 + 标准赛制合法的分配：
# 主 [6,7,8]=碧波卫(蓝)x3 + [13]=紫电骑士(红/蓝)；红=1 蓝=4，条件红→蓝满足
# 备 [21]=原石傀儡(中立)
LEGAL_MAIN = [6, 7, 8, 13]
LEGAL_SIDE = [21]


def _auth(client, username, password="demo1234"):
    r = client.post("/api/auth/login",
                    json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _new_draft(client, headers, name):
    r = client.post("/api/builder/drafts",
                    json={"name": name, "leader_id": LEADER,
                          "rules_set_id": RULESET}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _assign(client, headers, draft_id, main_seqs, side_seqs, all_seqs):
    assignment = {s: ZONE_COLLECTION for s in all_seqs}
    for s in main_seqs:
        assignment[s] = ZONE_MAIN
    for s in side_seqs:
        assignment[s] = ZONE_SIDE
    r = client.put(f"/api/builder/drafts/{draft_id}/zones",
                   json={"assignments": assignment}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _all_seqs(client, headers):
    r = client.get("/api/builder/collection", headers=headers)
    assert r.status_code == 200
    return [c["seq"] for c in r.json()["copies"]]


def _legal_assignment(client, headers, draft_id):
    seqs = _all_seqs(client, headers)
    return _assign(client, headers, draft_id, LEGAL_MAIN, LEGAL_SIDE, seqs)


# ---------------------------------------------------------------- 收藏与元数据

def test_collection_seeded_with_unique_identities(client, alice):
    meta = client.get("/api/builder/meta", headers=alice).json()
    assert any(rs["rules_set_id"] == RULESET for rs in meta["rule_sets"])
    r = client.get("/api/builder/collection", headers=alice)
    copies = r.json()["copies"]
    seqs = [c["seq"] for c in copies]
    # 副本号唯一
    assert len(seqs) == len(set(seqs))
    # 稀有度非负整数、每张都有类别集合与牌名
    assert all(isinstance(c["rarity"], int) and c["rarity"] >= 0 for c in copies)
    assert all(c["name"] and c["categories"] for c in copies)
    # 同名副本牌面与类别相同
    by_name: dict[str, list[dict]] = {}
    for c in copies:
        by_name.setdefault(c["name"], []).append(c)
    for group in by_name.values():
        cats = {tuple(g["categories"]) for g in group}
        battle = {g["battle_card_id"] for g in group}
        assert len(cats) == 1 and len(battle) == 1


def test_multi_label_counts_toward_every_category_and_locates(client, alice):
    draft_id = _new_draft(client, alice, "multi-label")
    seqs = _all_seqs(client, alice)
    # 13,14 紫电骑士（红/蓝 双标签）+ 6,7 蓝：红类被双标签计成 2，超过红上限 1
    body = _assign(client, alice, draft_id, [13, 14, 6, 7], [21], seqs)
    codes = [c["code"] for c in body["conflicts"]]
    assert "main_category_cap" in codes
    cap = next(c for c in body["conflicts"] if c["code"] == "main_category_cap")
    assert cap["category"] == "red"
    # 冲突能定位到具体相关副本（双标签 13、14）
    assert set(cap["related_seqs"]) >= {13, 14}
    assert body["legal"] is False  # 不合法草稿仍可保存/读取


def test_condition_rule_conflict_when_red_without_enough_blue(client, alice):
    draft_id = _new_draft(client, alice, "condition")
    seqs = _all_seqs(client, alice)
    # 主牌含红（1、23 带红标签）但蓝类计数 0 -> 触发条件规则，同时红超限
    body = _assign(client, alice, draft_id, [1, 23, 21, 22], [6], seqs)
    codes = {c["code"] for c in body["conflicts"]}
    assert "condition_rule" in codes
    cond = next(c for c in body["conflicts"] if c["code"] == "condition_rule")
    assert cond["related_seqs"]  # 可定位


def test_leader_disallows_double_label_requiring_all_categories(client, alice):
    # 红翎队长不允许绿；青岚猎手(蓝/绿)是双标签，不能“任选蓝”而进主备
    draft_id = _new_draft(client, alice, "leader")
    seqs = _all_seqs(client, alice)
    body = _assign(client, alice, draft_id, [16, 6, 7, 8], [21], seqs)
    codes = {c["code"] for c in body["conflicts"]}
    assert "leader_category" in codes
    lead = next(c for c in body["conflicts"] if c["code"] == "leader_category")
    assert 16 in lead["related_seqs"]


# ---------------------------------------------------------------- 锁定与修复

def test_locked_copy_cannot_move_and_locked_conflict_is_infeasible(client, alice):
    draft_id = _new_draft(client, alice, "lock")
    seqs = _all_seqs(client, alice)
    _assign(client, alice, draft_id, [1, 2, 6, 7], [21], seqs)
    # 锁定两张红牌在主牌
    for s in (1, 2):
        r = client.post(f"/api/builder/drafts/{draft_id}/lock",
                        json={"copy_seq": s, "locked": True}, headers=alice)
        assert r.status_code == 200 and r.json()["entries"][s - 1]["locked"]
    # 移动锁定牌被拒
    r = client.post(f"/api/builder/drafts/{draft_id}/move",
                    json={"copy_seq": 1, "target_zone": ZONE_COLLECTION},
                    headers=alice)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "copy_locked"
    # 修复：两张红牌锁死主牌、红上限 1 -> 已证无解
    r = client.post(f"/api/builder/drafts/{draft_id}/repair",
                    json={"budget_ms": 2000}, headers=alice)
    assert r.status_code == 200
    sug = r.json()
    assert sug["optimality"] == "infeasible"
    assert sug["proven_optimal"] is True and not sug["assignment"]


def test_repair_problem_example_flow_and_apply(client, alice):
    draft_id = _new_draft(client, alice, "repair")
    seqs = _all_seqs(client, alice)
    # 构造与题面同构：主牌两张红(1,2)+两张蓝(6,7)，备 21；红超限
    _assign(client, alice, draft_id, [1, 2, 6, 7], [21], seqs)
    r = client.post(f"/api/builder/drafts/{draft_id}/repair",
                    json={"budget_ms": 2000}, headers=alice)
    sug = r.json()
    assert sug["optimality"] == "optimal"
    # 分步解释齐全且最终核验合法
    steps = [s["step"] for s in sug["explanation"]]
    assert steps == ["move_out", "cross_zone", "add_in", "final_check"]
    assert sug["explanation"][-1]["legal"] is True
    # 确认前原稿不动：仍然不合法
    before = client.get(f"/api/builder/drafts/{draft_id}", headers=alice).json()
    assert before["legal"] is False
    # 应用建议
    r = client.post(
        f"/api/builder/drafts/{draft_id}/suggestions/{sug['id']}/confirm",
        headers=alice,
    )
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["legal"] is True
    zones = {e["seq"]: e["zone"] for e in after["entries"]}
    assert len([z for z in zones.values() if z == ZONE_MAIN]) == 4
    assert len([z for z in zones.values() if z == ZONE_SIDE]) == 1


def test_leader_change_invalidates_old_suggestion(client, alice):
    draft_id = _new_draft(client, alice, "stale")
    seqs = _all_seqs(client, alice)
    _assign(client, alice, draft_id, [1, 2, 6, 7], [21], seqs)
    sug = client.post(f"/api/builder/drafts/{draft_id}/repair",
                      json={"budget_ms": 2000}, headers=alice).json()
    # 求解后、确认前更换领队（模拟求解中领队变化）
    r = client.patch(f"/api/builder/drafts/{draft_id}",
                     json={"leader_id": "leader_green_banner"}, headers=alice)
    assert r.status_code == 200
    # 确认旧建议 -> 409 失效，要求重新求解，原稿未被改动
    r = client.post(
        f"/api/builder/drafts/{draft_id}/suggestions/{sug['id']}/confirm",
        headers=alice,
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "suggestion_stale"
    draft = client.get(f"/api/builder/drafts/{draft_id}", headers=alice).json()
    zones = {e["seq"]: e["zone"] for e in draft["entries"]}
    assert zones[1] == ZONE_MAIN  # 原稿保留


def test_editing_draft_after_suggestion_makes_it_stale(client, alice):
    draft_id = _new_draft(client, alice, "stale2")
    seqs = _all_seqs(client, alice)
    _assign(client, alice, draft_id, [1, 2, 6, 7], [21], seqs)
    sug = client.post(f"/api/builder/drafts/{draft_id}/repair",
                      json={}, headers=alice).json()
    # 手动拖一张牌，改了原稿
    client.post(f"/api/builder/drafts/{draft_id}/move",
                json={"copy_seq": 6, "target_zone": ZONE_COLLECTION},
                headers=alice)
    r = client.post(
        f"/api/builder/drafts/{draft_id}/suggestions/{sug['id']}/confirm",
        headers=alice,
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "suggestion_stale"


# ---------------------------------------------------------------- 出战占用并发

def _create_room(client, headers):
    return client.post("/api/rooms", json={"rules_version": RULES},
                       headers=headers).json()["code"]


def test_two_rooms_concurrent_commit_only_one_occupies(client, app, alice):
    seqs = _all_seqs(client, alice)
    draft_id = _new_draft(client, alice, "race")
    _legal_assignment(client, alice, draft_id)
    code1 = _create_room(client, alice)
    code2 = _create_room(client, alice)

    results = []
    barrier = threading.Barrier(2)

    def worker(code):
        c = __import__("fastapi.testclient", fromlist=["TestClient"]).TestClient(app)
        token = client.post("/api/auth/login",
                            json={"username": "alice", "password": "demo1234"}
                            ).json()["token"]
        h = {"Authorization": f"Bearer {token}"}
        barrier.wait()
        r = c.post(f"/api/builder/rooms/{code}/loadout",
                   json={"draft_id": draft_id, "rules_version": RULES}, headers=h)
        results.append((r.status_code, r.json() if r.status_code != 200 else {}))

    t1 = threading.Thread(target=worker, args=(code1,))
    t2 = threading.Thread(target=worker, args=(code2,))
    t1.start(); t2.start(); t1.join(); t2.join()
    statuses = sorted(s for s, _ in results)
    assert statuses == [200, 409], results
    err = next(b for s, b in results if s == 409)
    assert err["detail"]["code"] == "copies_busy"

    # 失败一方没有产生任何占用/冻结清单（无部分占用）
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        active = db.scalars(select(CopyOccupancy).where(
            CopyOccupancy.owner_id == _uid(db, "alice"),
            CopyOccupancy.status == "active")).all()
        occupied_seqs = sorted(o.copy_seq for o in active)
        assert occupied_seqs == sorted(LEGAL_MAIN + LEGAL_SIDE)
        games = {o.game_id for o in active}
        assert len(games) == 1  # 只属于一个房间
    finally:
        db.close()


def test_same_account_two_drafts_share_free_copy_until_occupied(client, alice):
    seqs = _all_seqs(client, alice)
    d1 = _new_draft(client, alice, "share-a")
    d2 = _new_draft(client, alice, "share-b")
    # 两份草稿都引用同一空闲副本 6，互不冲突（草稿不产生占用）
    for d in (d1, d2):
        body = _assign(client, alice, d, [6, 7, 8, 13], [21], seqs)
        assert all(e["occupied_game_id"] is None
                   for e in body["entries"] if e["seq"] == 6)
    # 占用 d1 后，d2 能看到副本 6 已被某局占用，但草稿仍可打开
    code = _create_room(client, alice)
    r = client.post(f"/api/builder/rooms/{code}/loadout",
                    json={"draft_id": d1, "rules_version": RULES}, headers=alice)
    assert r.status_code == 200
    view = client.get(f"/api/builder/drafts/{d2}", headers=alice).json()
    seq6 = next(e for e in view["entries"] if e["seq"] == 6)
    assert seq6["occupied_game_id"] is not None


def test_illegal_draft_rejected_at_commit_without_partial_occupancy(client, alice):
    seqs = _all_seqs(client, alice)
    draft_id = _new_draft(client, alice, "illegal-commit")
    _assign(client, alice, draft_id, [1, 2, 6, 7], [21], seqs)  # 红超限
    code = _create_room(client, alice)
    r = client.post(f"/api/builder/rooms/{code}/loadout",
                    json={"draft_id": draft_id, "rules_version": RULES},
                    headers=alice)
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "loadout_not_legal"
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        assert db.scalar(select(CopyOccupancy)) is None
        assert db.scalar(select(FrozenLoadout)) is None
    finally:
        db.close()


# ---------------------------------------------------------------- 发牌一致性与冻结

def test_occupancy_matches_actual_deal_and_draft_edits_freeze(client, alice, bob):
    seqs = _all_seqs(client, alice)
    da = _new_draft(client, alice, "deal-a")
    _legal_assignment(client, alice, da)
    dbob = _new_draft(client, bob, "deal-b")
    _legal_assignment(client, bob, dbob)

    code = _create_room(client, alice)
    client.post("/api/rooms/join", json={"code": code, "rules_version": RULES},
                headers=bob)
    for h, d in ((alice, da), (bob, dbob)):
        r = client.post(f"/api/builder/rooms/{code}/loadout",
                        json={"draft_id": d, "rules_version": RULES}, headers=h)
        assert r.status_code == 200, r.text
    room = client.get(f"/api/rooms/{code}", headers=alice).json()
    assert room["host_loadout_committed"] and room["guest_loadout_committed"]

    # 双方确认开局
    client.post(f"/api/rooms/{code}/confirm",
                json={"rules_version": RULES}, headers=alice)
    r = client.post(f"/api/rooms/{code}/confirm",
                    json={"rules_version": RULES}, headers=bob)
    assert r.status_code == 200 and r.json()["status"] == "active"

    from app.database import SessionLocal
    from app.models import GameSession
    db = SessionLocal()
    try:
        room_row = db.scalar(select(GameSession).where(GameSession.code == code))
        # 实际发牌：主牌 4 张全部实例化，来源副本号恰为冻结主牌；备牌 21 不实例化
        cards = db.scalars(select(CardInstance).where(
            CardInstance.session_id == room_row.id,
            CardInstance.owner_slot == 0)).all()
        assert len(cards) == 4
        assert sorted(c.source_copy_seq for c in cards) == sorted(LEGAL_MAIN)
        assert all(c.source_copy_seq is not None for c in cards)
        assert all(c.source_copy_seq != 21 for c in cards)
        # 占用与发牌一致（只看房主 alice 自己的占用；对手有独立收藏与副本号）
        alice_uid = _uid(db, "alice")
        occ = db.scalars(select(CopyOccupancy).where(
            CopyOccupancy.game_id == room_row.id,
            CopyOccupancy.owner_id == alice_uid,
            CopyOccupancy.status == "active")).all()
        assert sorted(o.copy_seq for o in occ) == sorted(LEGAL_MAIN + LEGAL_SIDE)
    finally:
        db.close()

    # 开局后改草稿，不改变已冻结的主牌堆数量与来源
    client.post(f"/api/builder/drafts/{da}/move",
                json={"copy_seq": 6, "target_zone": ZONE_COLLECTION},
                headers=alice)
    state = client.get(f"/api/rooms/{code}/state", headers=alice).json()
    me = next(p for p in state["players"] if p["slot"] == state["your_slot"])
    total = me["hand_count"] + me["deck_count"]
    assert total == 4  # 仍是冻结的 4 张主牌


def test_occupancy_released_after_game_but_source_kept(client, alice, bob):
    seqs = _all_seqs(client, alice)
    da = _new_draft(client, alice, "rel-a")
    _legal_assignment(client, alice, da)
    dbob = _new_draft(client, bob, "rel-b")
    _legal_assignment(client, bob, dbob)
    code = _create_room(client, alice)
    client.post("/api/rooms/join", json={"code": code, "rules_version": RULES},
                headers=bob)
    for h, d in ((alice, da), (bob, dbob)):
        client.post(f"/api/builder/rooms/{code}/loadout",
                    json={"draft_id": d, "rules_version": RULES}, headers=h)
    client.post(f"/api/rooms/{code}/confirm",
                json={"rules_version": RULES}, headers=alice)
    client.post(f"/api/rooms/{code}/confirm",
                json={"rules_version": RULES}, headers=bob)

    from app.database import SessionLocal
    from app.models import GamePlayer, GameSession
    db = SessionLocal()
    try:
        room_row = db.scalar(select(GameSession).where(GameSession.code == code))
        # 直接把双方生命压到 0 并走引擎收尾，模拟终局释放
        for p in room_row.players:
            p.health = 0
        from app import engine
        engine._finish_if_hero_down(db, room_row, [])
        db.commit()
        occ = db.scalars(select(CopyOccupancy).where(
            CopyOccupancy.game_id == room_row.id)).all()
        assert occ and all(o.status == "released" for o in occ)
        assert all(o.released_at is not None for o in occ)  # 来源行保留
        # 释放后同一副本可在新房间再次出战
        assert room_row.status == "finished"
    finally:
        db.close()

    code2 = _create_room(client, alice)
    r = client.post(f"/api/builder/rooms/{code2}/loadout",
                    json={"draft_id": da, "rules_version": RULES}, headers=alice)
    assert r.status_code == 200


def _uid(db, username):
    from app.models import User
    return db.scalar(select(User.id).where(User.username == username))
