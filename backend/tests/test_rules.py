"""规则引擎测试：开局常量、出牌/能量、召唤失调、守卫、互击、胜负与疲劳。"""
from sqlalchemy import select

from app.cards import get_card
from app.models import CardInstance
from tests.conftest import (
    empty_deck,
    get_player,
    get_room,
    play,
    put_board_unit,
    set_energy,
    set_hand,
    set_health,
)


def test_starting_constants(client, started_game, alice, bob):
    code, sa, sb = started_game
    for state in (sa, sb):
        assert state["version"] == 1
        assert state["turn_number"] == 1
        for p in state["players"]:
            assert p["health"] == 6          # 每人生命 6
    first = sa["active_slot"]
    active_view = next(p for p in sa["players"] if p["slot"] == first)
    idle_view = next(p for p in sa["players"] if p["slot"] != first)
    # 起手3张；先手回合初再抽1 -> 4 手牌、16 牌库、3 能量
    assert active_view["hand_count"] == 4
    assert active_view["deck_count"] == 16
    assert active_view["energy"] == 3
    # 后手尚未开始回合：3 手牌、17 牌库、0 能量
    assert idle_view["hand_count"] == 3
    assert idle_view["deck_count"] == 17
    assert idle_view["energy"] == 0
    # 不应出现疲劳事件（修复 flush 前的回归保护）
    assert all(d["type"] != "fatigue" for ev in sa["log"] for d in ev["details"])


def test_play_unit_consumes_energy_and_summoning_sickness(client, started_game,
                                                          alice, bob, db):
    code, sa, _ = started_game
    slot = sa["active_slot"]
    headers = alice if slot == 0 else bob
    room = get_room(db, code)
    set_hand(db, room, slot, ["recruit"])
    set_energy(db, room, slot, 3)
    state_before = client.get(f"/api/rooms/{code}/state", headers=headers).json()

    r = play(client, headers, code, "req-play-1", state_before["version"],
             action_type="play_card", card_uid=state_before["players"][slot]["hand"][0]["uid"])
    assert r.status_code == 200, r.text
    state = r.json()
    me = state["players"][slot]
    assert me["energy"] == 2  # 3 - 费用1
    assert len(me["board"]) == 1
    unit = me["board"][0]
    assert unit["can_attack"] is False  # 登场回合禁攻
    assert unit["attack"] == 1 and unit["current_health"] == 1

    # 登场回合尝试攻击 -> 非法，不耗资源
    bad = play(client, headers, code, "req-play-1b", state["version"],
               action_type="attack", card_uid=unit["uid"], target_type="hero")
    assert bad.status_code == 422
    assert bad.json()["detail"]["code"] == "cannot_attack"
    again = client.get(f"/api/rooms/{code}/state", headers=headers).json()
    assert again["version"] == state["version"]  # 版本未推进
    assert again["players"][slot]["energy"] == 2


def test_not_enough_energy_rejected_without_change(client, started_game,
                                                    alice, bob, db):
    code, sa, sb = started_game
    slot = sa["active_slot"]
    headers = alice if slot == 0 else bob
    room = get_room(db, code)
    set_hand(db, room, slot, ["giant"])  # 费用4
    set_energy(db, room, slot, 3)
    uid = db.scalar(
        select(CardInstance.uid).where(
            CardInstance.session_id == room.id,
            CardInstance.owner_slot == slot,
            CardInstance.zone == "hand",
        )
    )
    r = play(client, headers, code, "req-energy-1", sa["version"],
             action_type="play_card", card_uid=uid)
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "not_enough_energy"
    state = client.get(f"/api/rooms/{code}/state", headers=headers).json()
    assert state["version"] == sa["version"]
    assert state["players"][slot]["energy"] == 3
    assert state["players"][slot]["hand_count"] == 1


def test_guard_forces_target(client, started_game, alice, bob, db):
    code, sa, _ = started_game
    atk_slot = sa["active_slot"]
    def_slot = 1 - atk_slot
    atk_headers = alice if atk_slot == 0 else bob
    room = get_room(db, code)
    attacker = put_board_unit(db, room, atk_slot, "knight")
    guard = put_board_unit(db, room, def_slot, "guard_trainee")
    put_board_unit(db, room, def_slot, "wolf")  # 非守卫

    # 有守卫时攻击主角 -> 拒绝
    r = play(client, atk_headers, code, "req-guard-1", sa["version"],
             action_type="attack", card_uid=attacker.uid, target_type="hero")
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "guard_required"

    # 攻击非守卫单位 -> 同样拒绝
    wolf = next(u for u in client.get(f"/api/rooms/{code}/state",
                                      headers=atk_headers).json()["players"][def_slot]["board"]
                if u["card_id"] == "wolf")
    r2 = play(client, atk_headers, code, "req-guard-2", sa["version"],
              action_type="attack", card_uid=attacker.uid,
              target_type="unit", target_uid=wolf["uid"])
    assert r2.status_code == 422
    assert r2.json()["detail"]["code"] == "guard_required"

    # 攻击守卫 -> 合法；互击同时伤害（骑士4/3 vs 守卫1/3：守卫死，骑士剩2血）
    r3 = play(client, atk_headers, code, "req-guard-3", sa["version"],
              action_type="attack", card_uid=attacker.uid,
              target_type="unit", target_uid=guard.uid)
    assert r3.status_code == 200, r3.text
    state = r3.json()
    defender_board = state["players"][def_slot]["board"]
    assert all(u["uid"] != guard.uid for u in defender_board)  # 守卫已移亡
    knight = next(u for u in state["players"][atk_slot]["board"]
                  if u["uid"] == attacker.uid)
    assert knight["current_health"] == 2  # 3 - 1
    assert knight["attacks_used"] == 1 and knight["can_attack"] is False

    # 每回合最多攻击一次
    r4 = play(client, atk_headers, code, "req-guard-4", state["version"],
              action_type="attack", card_uid=attacker.uid, target_type="hero")
    assert r4.status_code == 422
    assert r4.json()["detail"]["code"] == "cannot_attack"


def test_spell_damage_and_graveyard(client, started_game, alice, bob, db):
    code, sa, _ = started_game
    slot = sa["active_slot"]
    enemy = 1 - slot
    headers = alice if slot == 0 else bob
    room = get_room(db, code)
    set_hand(db, room, slot, ["firebolt"])
    target = put_board_unit(db, room, enemy, "wolf")  # 2/2
    state0 = client.get(f"/api/rooms/{code}/state", headers=headers).json()

    r = play(client, headers, code, "req-spell-1", state0["version"],
             action_type="play_card", card_uid=state0["players"][slot]["hand"][0]["uid"],
             target_type="unit", target_uid=target.uid)
    assert r.status_code == 200, r.text
    state = r.json()
    # 2 点伤害击杀 2/2，单位进入墓地，法术进入自己墓地
    assert all(u["uid"] != target.uid for u in state["players"][enemy]["board"])
    assert any(g["uid"] == target.uid for g in state["players"][enemy]["graveyard"])
    assert state["players"][slot]["energy"] == 1  # 3 - 2
    assert len(state["players"][slot]["graveyard"]) == 1


def test_turn_switch_refresh_energy_draw_and_ready(client, started_game, alice, bob):
    code, sa, _ = started_game
    first = sa["active_slot"]
    second = 1 - first
    h_first = alice if first == 0 else bob
    h_second = bob if first == 0 else alice

    r = play(client, h_first, code, "req-end-1", sa["version"],
             action_type="end_turn")
    assert r.status_code == 200
    state = r.json()
    assert state["active_slot"] == second
    assert state["turn_number"] == 2
    me = state["players"][second]
    assert me["energy"] == 3
    assert me["hand_count"] == 4  # 起手3 + 回合初抽1


def test_fatigue_when_deck_empty(client, started_game, alice, bob, db):
    code, sa, _ = started_game
    first = sa["active_slot"]
    second = 1 - first
    h_first = alice if first == 0 else bob
    h_second = bob if first == 0 else alice
    room = get_room(db, code)
    empty_deck(db, room, second)
    hp_before = get_player(db, room, second).health

    r = play(client, h_first, code, "req-fat-1", sa["version"],
             action_type="end_turn")
    assert r.status_code == 200
    state = r.json()
    second_view = state["players"][second]
    assert second_view["health"] == hp_before - 1
    assert any(d["type"] == "fatigue" for d in state["log"][-1]["details"])


def test_hero_reaches_zero_game_over(client, started_game, alice, bob, db):
    code, sa, _ = started_game
    first = sa["active_slot"]
    second = 1 - first
    h_first = alice if first == 0 else bob
    room = get_room(db, code)
    set_health(db, room, second, 2)
    set_hand(db, room, first, ["lightning"])  # 3 点伤害直取主角
    state0 = client.get(f"/api/rooms/{code}/state", headers=h_first).json()

    r = play(client, h_first, code, "req-kill-1", state0["version"],
             action_type="play_card",
             card_uid=state0["players"][first]["hand"][0]["uid"],
             target_type="hero")
    assert r.status_code == 200
    state = r.json()
    assert state["status"] == "finished"
    assert state["winner_slot"] == first
    # 结束后不能再动作
    r2 = play(client, h_first, code, "req-kill-2", state["version"],
              action_type="end_turn")
    assert r2.status_code == 422
    assert r2.json()["detail"]["code"] == "game_not_active"


def test_double_zero_is_draw(client, started_game, alice, bob, db):
    """同次结算双方主角都 <=0 -> 平局（winner_slot=-1）。

    现有牌组中一次动作只会让一个主角受伤，双零属于规则要求的防御性分支，
    因此在引擎层直接构造双零局面验证结算逻辑。
    """
    from app import engine

    code, sa, _ = started_game
    first = sa["active_slot"]
    second = 1 - first
    room = get_room(db, code)
    set_health(db, room, first, 0)
    set_health(db, room, second, 0)
    db.refresh(room)

    details: list[dict] = []
    engine._finish_if_hero_down(db, room, details)
    engine._add_event(db, room, details)
    db.commit()
    db.refresh(room)

    assert room.status == "finished"
    assert room.winner_slot == -1  # 平局标记
    assert any(d["type"] == "game_draw" for d in details)

    # 对外状态同样呈现平局
    h_first = alice if first == 0 else bob
    state = client.get(f"/api/rooms/{code}/state", headers=h_first).json()
    assert state["status"] == "finished"
    assert state["winner_slot"] == -1


def test_fatigue_lethal_ends_game_immediately(client, started_game, alice, bob, db):
    """疲劳把主角压到 0：该结束回合动作提交后对局立即结束，不留给濒死方行动窗口。"""
    code, sa, _ = started_game
    first = sa["active_slot"]
    second = 1 - first
    h_first = alice if first == 0 else bob
    room = get_room(db, code)
    empty_deck(db, room, second)
    set_health(db, room, second, 1)

    r = play(client, h_first, code, "req-fat-lethal-1", sa["version"],
             action_type="end_turn")
    assert r.status_code == 200
    state = r.json()
    assert state["status"] == "finished"
    # 疲劳致死的是 second，故 first 获胜（不会出现平局）
    assert state["winner_slot"] == first
    assert any(d["type"] == "fatigue" for d in state["log"][-1]["details"])
    assert any(d["type"] == "game_over" for d in state["log"][-1]["details"])


def test_spell_cannot_bypass_guard_to_hero(client, started_game, alice, bob, db):
    """守卫在场时，法术也不能绕开守卫打主角或打非守卫单位。"""
    code, sa, _ = started_game
    slot = sa["active_slot"]
    enemy = 1 - slot
    headers = alice if slot == 0 else bob
    room = get_room(db, code)
    set_hand(db, room, slot, ["lightning"])  # 3 点直伤
    guard = put_board_unit(db, room, enemy, "guard_trainee")
    other = put_board_unit(db, room, enemy, "wolf")
    state0 = client.get(f"/api/rooms/{code}/state", headers=headers).json()
    spell_uid = state0["players"][slot]["hand"][0]["uid"]
    version = state0["version"]

    # 法术指向主角 -> 守卫拦截
    r1 = play(client, headers, code, "spell-guard-1", version,
              action_type="play_card", card_uid=spell_uid, target_type="hero")
    assert r1.status_code == 422
    assert r1.json()["detail"]["code"] == "guard_required"

    # 法术指向非守卫单位 -> 同样拦截
    r2 = play(client, headers, code, "spell-guard-2", version,
              action_type="play_card", card_uid=spell_uid,
              target_type="unit", target_uid=other.uid)
    assert r2.status_code == 422
    assert r2.json()["detail"]["code"] == "guard_required"

    # 非法操作不耗资源：能量与手牌都不变
    fresh = client.get(f"/api/rooms/{code}/state", headers=headers).json()
    assert fresh["version"] == version
    assert fresh["players"][slot]["hand_count"] == 1

    # 法术指向守卫 -> 合法（3 点伤害击杀 1/3 见习守卫）
    r3 = play(client, headers, code, "spell-guard-3", version,
              action_type="play_card", card_uid=spell_uid,
              target_type="unit", target_uid=guard.uid)
    assert r3.status_code == 200, r3.text
    state = r3.json()
    assert all(u["uid"] != guard.uid for u in state["players"][enemy]["board"])


def test_illegal_action_does_not_touch_resources(client, started_game, alice, bob):
    code, sa, _ = started_game
    first = sa["active_slot"]
    second = 1 - first
    h_second = bob if first == 0 else alice
    # 非回合玩家尝试结束回合 -> 422，局面不变
    r = play(client, h_second, code, "req-turn-1", sa["version"],
             action_type="end_turn")
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "not_your_turn"
    state = client.get(f"/api/rooms/{code}/state", headers=h_second).json()
    assert state["version"] == sa["version"]
    assert state["active_slot"] == first
