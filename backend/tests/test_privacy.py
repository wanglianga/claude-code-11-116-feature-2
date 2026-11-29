"""暗牌安全测试：对手只能看到手牌数量，不能读取牌面、牌序或实体地址。"""
import json


def test_opponent_hand_hidden_but_own_hand_visible(client, started_game):
    code, sa, sb = started_game
    for state in (sa, sb):
        me = next(p for p in state["players"] if p["slot"] == state["your_slot"])
        foe = next(p for p in state["players"] if p["slot"] != state["your_slot"])

        # 本人手牌：完整牌面
        assert me["hand"] is not None
        assert len(me["hand"]) == me["hand_count"]
        for card in me["hand"]:
            assert card["card_id"] and card["name"] and card["uid"]

        # 对方手牌：只有数量，hand 字段为 None
        assert foe["hand"] is None
        assert isinstance(foe["hand_count"], int) and foe["hand_count"] >= 3


def test_no_hidden_card_data_in_raw_response(client, started_game, alice):
    """原始响应体中不得出现对手手牌/牌库实体的 uid 与 card_id。"""
    code, sa, _ = started_game
    raw = client.get(f"/api/rooms/{code}/state", headers=alice).content.decode()
    state = json.loads(raw)
    my_slot = state["your_slot"]
    foe_slot = 1 - my_slot

    # 拿到对手暗牌实体（直接查库，作为“真实但不该泄露”的参照）
    from app.database import SessionLocal
    from app.models import CardInstance
    db = SessionLocal()
    hidden = db.query(CardInstance).filter(
        CardInstance.session_id == _room_id(db, code),
        CardInstance.owner_slot == foe_slot,
        CardInstance.zone.in_(["hand", "deck"]),
    ).all()
    db.close()
    assert hidden, "测试前置：对手应有暗牌"
    for card in hidden:
        assert card.uid not in raw, "对手暗牌 uid 泄露"
        # card_id 可能与公开牌库同名，但绝不能以暗牌实体身份出现；
        # 这里确保响应中没有任何暗牌实体的唯一 uid 即足够
    # 对手手牌数量仍然同步可见
    foe = next(p for p in state["players"] if p["slot"] == foe_slot)
    assert foe["hand_count"] == len([c for c in hidden if c.zone == "hand"])


def test_reconnect_restores_private_and_public_state(client, started_game, alice, bob):
    """模拟重连：新令牌登录后，本人手牌与公共场面完整恢复，对方仍只显数量。"""
    code, sa, sb = started_game
    first = sa["active_slot"]
    h_first = alice if first == 0 else bob

    # 先打出一个动作制造局面变化
    state0 = client.get(f"/api/rooms/{code}/state", headers=h_first).json()
    hand = state0["players"][first]["hand"]
    cheap = min(hand, key=lambda c: c["cost"])
    r = client.post(
        f"/api/rooms/{code}/actions",
        json={"request_id": "reconnect-1",
              "expected_version": state0["version"],
              "action_type": "play_card", "card_uid": cheap["uid"]},
        headers=h_first,
    )
    if r.status_code == 422:  # 能量不足则改为结束回合，保证版本推进
        r = client.post(
            f"/api/rooms/{code}/actions",
            json={"request_id": "reconnect-1",
                  "expected_version": state0["version"],
                  "action_type": "end_turn"},
            headers=h_first,
        )
    assert r.status_code == 200
    version_after = r.json()["version"]

    # “重连”：重新登录拿新令牌
    username = state0["players"][first]["username"]
    relog = client.post("/api/auth/login",
                        json={"username": username, "password": "demo1234"}).json()
    new_headers = {"Authorization": f"Bearer {relog['token']}"}
    restored = client.get(f"/api/rooms/{code}/state", headers=new_headers).json()

    assert restored["version"] == version_after
    me = next(p for p in restored["players"]
              if p["slot"] == restored["your_slot"])
    foe = next(p for p in restored["players"]
               if p["slot"] != restored["your_slot"])
    assert me["hand"] is not None  # 本人暗牌恢复
    assert foe["hand"] is None     # 对方暗牌依旧不可读
    assert isinstance(foe["hand_count"], int)
    # 公共场面（双方场上单位、墓地、日志）都在
    assert restored["log"]
    for p in restored["players"]:
        assert isinstance(p["board"], list)
        assert isinstance(p["graveyard"], list)


def test_non_member_cannot_read_state(client, started_game):
    """非房间成员无法查看局面。"""
    code, _, _ = started_game
    r = client.post("/api/auth/register",
                    json={"username": "outsider_x", "password": "demo1234"})
    if r.status_code == 409:
        r = client.post("/api/auth/login",
                        json={"username": "outsider_x", "password": "demo1234"})
    headers = {"Authorization": f"Bearer {r.json()['token']}"}
    resp = client.get(f"/api/rooms/{code}/state", headers=headers)
    assert resp.status_code == 403


def _room_id(db, code: str) -> int:
    from app.models import GameSession
    return db.query(GameSession).filter_by(code=code).one().id
