"""并发协议测试：同局请求行锁串行、版本冲突、请求号幂等、事务重试。"""
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app import engine
from app.models import CardInstance
from tests.conftest import get_room, play, put_board_unit, set_energy, set_hand


def _login_new_client(app, username: str):
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"username": username,
                                        "password": "demo1234"})
    assert r.status_code == 200
    return c, {"Authorization": f"Bearer {r.json()['token']}"}


def test_two_pages_playing_same_card_only_one_wins(client, app, started_game, db):
    code, sa, _ = started_game
    slot = sa["active_slot"]
    username = sa["players"][slot]["username"]
    room = get_room(db, code)
    set_hand(db, room, slot, ["wolf"])
    set_energy(db, room, slot, 3)
    state0 = client.get(f"/api/rooms/{code}/state",
                        headers=_auth(client, username)).json()
    card_uid = state0["players"][slot]["hand"][0]["uid"]
    version = state0["version"]

    results = []
    barrier = threading.Barrier(2)

    def worker(req_id: str):
        c, headers = _login_new_client(app, username)
        barrier.wait()  # 尽量让两个请求同时到达
        r = c.post(
            f"/api/rooms/{code}/actions",
            json={"request_id": req_id, "expected_version": version,
                  "action_type": "play_card", "card_uid": card_uid},
            headers=headers,
        )
        results.append((r.status_code, r.json() if r.headers.get(
            "content-type", "").startswith("application/json") else None))

    t1 = threading.Thread(target=worker, args=("race-card-1",))
    t2 = threading.Thread(target=worker, args=("race-card-2",))
    t1.start(); t2.start(); t1.join(); t2.join()

    statuses = sorted(s for s, _ in results)
    assert statuses == [200, 409]
    conflict = next(b for s, b in results if s == 409)
    assert conflict["detail"]["code"] == "version_conflict"
    # 过期拒绝必须返回新局面
    assert conflict["detail"]["current_state"]["version"] == version + 1

    # 核卡实体：同一张牌只能被打出一次
    db.expire_all()
    room = get_room(db, code)
    board = db.query(CardInstance).filter_by(
        session_id=room.id, zone="board").all()
    hand = db.query(CardInstance).filter_by(
        session_id=room.id, zone="hand", owner_slot=slot).all()
    assert len(board) == 1 and board[0].uid == card_uid
    assert hand == []


def test_attack_and_end_turn_collision(client, app, started_game, db):
    code, sa, _ = started_game
    atk_slot = sa["active_slot"]
    username = sa["players"][atk_slot]["username"]
    room = get_room(db, code)
    attacker = put_board_unit(db, room, atk_slot, "wolf")
    set_energy(db, room, atk_slot, 3)
    version = client.get(f"/api/rooms/{code}/state",
                         headers=_auth(client, username)).json()["version"]

    results = []
    barrier = threading.Barrier(2)

    def worker(body: dict):
        c, headers = _login_new_client(app, username)
        barrier.wait()
        r = c.post(f"/api/rooms/{code}/actions", json=body, headers=headers)
        results.append(r.status_code)

    base = {"expected_version": version}
    t1 = threading.Thread(target=worker, args=({
        **base, "request_id": "race-turn-1", "action_type": "attack",
        "card_uid": attacker.uid, "target_type": "hero"},))
    t2 = threading.Thread(target=worker, args=({
        **base, "request_id": "race-turn-2", "action_type": "end_turn"},))
    t1.start(); t2.start(); t1.join(); t2.join()

    assert sorted(results) == [200, 409]
    # 版本只推进一次，场面自洽
    db.expire_all()
    room = get_room(db, code)
    assert room.version == version + 1


def test_same_request_id_is_idempotent_on_retry(client, started_game, db):
    """模拟“提交后丢回复再重试”：同一 request_id 重复提交只生效一次。"""
    code, sa, _ = started_game
    slot = sa["active_slot"]
    headers = _auth(client, sa["players"][slot]["username"])
    room = get_room(db, code)
    set_hand(db, room, slot, ["wolf"])
    set_energy(db, room, slot, 3)
    state0 = client.get(f"/api/rooms/{code}/state", headers=headers).json()
    card_uid = state0["players"][slot]["hand"][0]["uid"]
    payload = {"request_id": "idem-1", "expected_version": state0["version"],
               "action_type": "play_card", "card_uid": card_uid}

    r1 = client.post(f"/api/rooms/{code}/actions", json=payload, headers=headers)
    assert r1.status_code == 200
    assert r1.headers["X-Idempotent-Replay"] == "0"
    version_after = r1.json()["version"]

    # 重试：request_id 相同，即便 expected_version 已过期也走幂等重放
    r2 = client.post(f"/api/rooms/{code}/actions", json=payload, headers=headers)
    assert r2.status_code == 200
    assert r2.headers["X-Idempotent-Replay"] == "1"
    assert r2.json()["version"] == version_after

    # 能量只扣一次、场上只有一个单位
    db.expire_all()
    room = get_room(db, code)
    player = next(p for p in room.players if p.slot == slot)
    assert player.energy == 1  # 3 - 2
    assert db.query(CardInstance).filter_by(
        session_id=room.id, zone="board").count() == 1


def test_concurrent_duplicate_request_id_both_succeed_once(client, app,
                                                            started_game, db):
    """同一 request_id 并发提交：行锁串行后，第二请求幂等重放，效果只一次。"""
    code, sa, _ = started_game
    slot = sa["active_slot"]
    username = sa["players"][slot]["username"]
    room = get_room(db, code)
    set_hand(db, room, slot, ["wolf"])
    set_energy(db, room, slot, 3)
    state0 = client.get(f"/api/rooms/{code}/state",
                        headers=_auth(client, username)).json()
    card_uid = state0["players"][slot]["hand"][0]["uid"]
    payload = {"request_id": "idem-parallel-1",
               "expected_version": state0["version"],
               "action_type": "play_card", "card_uid": card_uid}

    results = []
    barrier = threading.Barrier(2)

    def worker():
        c, headers = _login_new_client(app, username)
        barrier.wait()
        r = c.post(f"/api/rooms/{code}/actions", json=payload, headers=headers)
        results.append(r.status_code)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start(); t2.start(); t1.join(); t2.join()

    assert results == [200, 200]
    db.expire_all()
    room = get_room(db, code)
    assert room.version == state0["version"] + 1
    assert db.query(CardInstance).filter_by(
        session_id=room.id, zone="board").count() == 1


def test_stale_version_returns_new_state_without_change(client, started_game):
    code, sa, _ = started_game
    slot = sa["active_slot"]
    headers = _auth(client, sa["players"][slot]["username"])
    # 先推进一个版本
    r = play(client, headers, code, "stale-0", sa["version"],
             action_type="end_turn")
    assert r.status_code == 200
    # 再用旧版本提交
    r2 = play(client, headers, code, "stale-1", sa["version"],
              action_type="end_turn")
    assert r2.status_code == 409
    body = r2.json()["detail"]
    assert body["current_state"]["version"] == sa["version"] + 1
    # 服务端不替玩家改目标：current_state 只是局面，不含任何动作改写
    assert "action_type" not in body["current_state"]


def test_action_transaction_retried_on_serialization_failure(monkeypatch,
                                                              started_game):
    """模拟死锁 (pgcode 40P01)：第一次失败、回滚重试后成功。"""
    code, sa, _ = started_game
    slot = sa["active_slot"]
    from app.database import SessionLocal
    from app.schemas import ActionIn
    from app.models import User

    db = SessionLocal()
    user = db.query(User).filter_by(
        username=sa["players"][slot]["username"]).one()
    action = ActionIn(request_id="retry-1", expected_version=sa["version"],
                      action_type="end_turn")

    calls = {"n": 0}
    original = engine._submit_once

    def flaky(session, c, u, a):
        calls["n"] += 1
        if calls["n"] == 1:
            class FakePg:
                pgcode = "40P01"
            raise OperationalError("SELECT 1", {}, FakePg())
        return original(session, c, u, a)

    monkeypatch.setattr(engine, "_submit_once", flaky)
    room = engine.submit_action(db, code, user, action)
    monkeypatch.undo()
    assert calls["n"] == 2
    assert room.version == sa["version"] + 1
    db.close()


def test_retry_gives_up_after_max_attempts(monkeypatch, started_game):
    code, sa, _ = started_game
    slot = sa["active_slot"]
    from app.database import SessionLocal
    from app.schemas import ActionIn
    from app.models import User

    db = SessionLocal()
    user = db.query(User).filter_by(
        username=sa["players"][slot]["username"]).one()
    action = ActionIn(request_id="retry-x", expected_version=sa["version"],
                      action_type="end_turn")

    class FakePg:
        pgcode = "40001"

    def always_fail(session, c, u, a):
        raise OperationalError("SELECT 1", {}, FakePg())

    monkeypatch.setattr(engine, "_submit_once", always_fail)
    with pytest.raises(OperationalError):
        engine.submit_action(db, code, user, action)
    monkeypatch.undo()
    db.rollback()
    # 全部回滚：版本未推进
    db.expire_all()
    room = get_room(db, code)
    assert room.version == sa["version"]
    db.close()


# ---------------------------------------------------------------- 辅助

def _auth(client, username: str) -> dict:
    r = client.post("/api/auth/login", json={"username": username,
                                             "password": "demo1234"})
    return {"Authorization": f"Bearer {r.json()['token']}"}
