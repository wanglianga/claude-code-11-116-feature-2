"""核心游戏服务：房间生命周期、规则引擎、并发控制与状态序列化。

并发协议（题目要求的“局面版本比较 + 事务重试”方案）：
1. 每个动作事务先 `SELECT ... FOR UPDATE` 锁定 game_sessions 行，同局请求天然串行，
   不同局互不阻塞；不依赖常驻队列。
2. 动作必须携带 request_id（幂等）与 expected_version（乐观检测）。
3. 版本过期 -> 拒绝并返回当前新局面，服务端绝不替玩家改目标。
4. 重复 request_id -> 幂等重放当前局面（应对“提交后丢回复再重试”）。
5. 死锁/序列化失败 -> 整事务回滚后有限次重试。
6. 所有规则校验先于任何落库修改，非法操作不耗资源；单个动作的出牌、能量、
   伤害、死亡与胜负在同一事务内原子提交。
"""
from __future__ import annotations

import json
import secrets
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from . import config
from .cards import CARD_LIBRARY, DECK_RECIPE, get_card
from .models import (
    CardInstance,
    FrozenLoadout,
    GameAction,
    GameEvent,
    GamePlayer,
    GameSession,
    User,
)
from .schemas import ActionIn, GameStateOut

# 状态接口中日志最多返回的事件条数
MAX_LOG_EVENTS = 50


class RuleError(Exception):
    """规则校验失败：HTTP 422，不产生任何资源变化。"""

    def __init__(self, code: str, detail: str):
        self.code = code
        self.detail = detail
        super().__init__(detail)


class VersionConflict(Exception):
    """expected_version 过期：HTTP 409，附带当前新局面。"""


# ---------------------------------------------------------------- 房间生命周期

def create_room(db: Session, user: User, rules_version: str) -> GameSession:
    if rules_version != config.RULES_VERSION:
        raise RuleError(
            "rules_version_mismatch",
            f"仅支持规则版 {config.RULES_VERSION}，收到 {rules_version}",
        )
    for _ in range(10):
        code = secrets.token_hex(3).upper()
        exists = db.scalar(select(GameSession.id).where(GameSession.code == code))
        if not exists:
            break
    else:  # pragma: no cover - 极小概率
        raise RuleError("room_create_failed", "房间码生成冲突，请重试")
    room = GameSession(
        code=code, rules_version=rules_version, status="lobby", host_id=user.id
    )
    db.add(room)
    db.flush()
    db.add(GamePlayer(session_id=room.id, user_id=user.id, slot=0))
    db.commit()
    db.refresh(room)
    return room


def join_room(db: Session, code: str, user: User, rules_version: str) -> GameSession:
    room = _get_room_for_update(db, code)
    if rules_version != room.rules_version:
        raise RuleError("rules_version_mismatch", "双方规则版不一致，无法加入")
    if room.status != "lobby":
        raise RuleError("room_not_open", "房间已开局或已结束")
    players = list(room.players)
    if any(p.user_id == user.id for p in players):
        return room  # 同一用户重入，幂等
    if len(players) >= 2:
        raise RuleError("room_full", "房间已满")
    db.add(GamePlayer(session_id=room.id, user_id=user.id, slot=1))
    db.commit()
    db.refresh(room)
    return room


def confirm_room(db: Session, code: str, user: User, rules_version: str) -> GameSession:
    room = _get_room_for_update(db, code)
    if rules_version != room.rules_version:
        raise RuleError("rules_version_mismatch", "确认的规则版与房间不一致")
    player = _player_of(room, user.id)
    if player is None:
        raise RuleError("not_in_room", "你不在该房间内")
    player.confirmed = True
    db.flush()
    players = sorted(room.players, key=lambda p: p.slot)
    if len(players) == 2 and all(p.confirmed for p in players):
        # 要么双方都提交冻结构筑清单，要么都不用（回退内置配方），不允许混局
        loadout_flags = [p.loadout_id is not None for p in players]
        if loadout_flags[0] != loadout_flags[1]:
            raise RuleError(
                "loadout_mismatch",
                "双方必须都提交出战清单，或都使用内置套牌，不能混用",
            )
        _start_game(db, room, players)
    db.commit()
    db.refresh(room)
    return room


def _start_game(db: Session, room: GameSession, players: list[GamePlayer]) -> None:
    """双方确认同一规则版后开局：洗牌、起手 3 张、决定先手、进入第一回合。

    若玩家已提交冻结构筑清单，则按清单的主牌副本发牌（实体记录来源副本号，
    备牌只保留在本场 FrozenLoadout 中、不实例化也不在对局中换入）；
    否则回退到内置 20 张套牌配方（兼容无构筑台的旧流程/测试）。
    """
    rng = secrets.SystemRandom()
    for player in players:
        loadout = (
            db.get(FrozenLoadout, player.loadout_id)
            if player.loadout_id is not None
            else None
        )
        if loadout is not None:
            cards = json.loads(loadout.cards_json)
            main_cards = [c for c in cards if c["zone"] == "main"]
            # (battle_card_id, 来源副本号)；备牌不进牌堆
            recipe = [(c["battle_card_id"], c["seq"]) for c in main_cards]
            rng.shuffle(recipe)
        else:
            recipe = [(cid, None) for cid in list(DECK_RECIPE)]
            rng.shuffle(recipe)
        # 前 3 张进手牌，其余进牌库
        for idx, (card_id, source_seq) in enumerate(recipe):
            zone = "hand" if idx < config.START_HAND_SIZE else "deck"
            zone_index = idx if zone == "hand" else idx - config.START_HAND_SIZE
            db.add(
                CardInstance(
                    uid=str(uuid.uuid4()),
                    session_id=room.id,
                    owner_slot=player.slot,
                    card_id=card_id,
                    zone=zone,
                    zone_index=zone_index,
                    source_copy_seq=source_seq,
                )
            )
        player.health = config.START_HEALTH
        player.hand_size = min(config.START_HAND_SIZE, len(recipe))
        player.deck_size = max(0, len(recipe) - config.START_HAND_SIZE)

    # 关键：先 flush 让卡牌实体对事务内后续 SELECT 可见，否则抽牌会误判空牌堆
    db.flush()
    first_slot = rng.randint(0, 1)
    room.first_player_slot = first_slot
    room.active_slot = first_slot
    room.turn_number = 1
    room.status = "active"
    room.started_at = datetime.now(timezone.utc)
    room.version = 1

    active = players[first_slot]
    active.energy = config.MAX_ENERGY
    details: list[dict] = [
        {"type": "game_started", "first_player_slot": first_slot},
    ]
    details.extend(_draw_card(db, room, active))  # 回合初抽 1（或疲劳）
    _add_event(db, room, details)
    _refresh_counts(db, room)


# ---------------------------------------------------------------- 动作提交

def submit_action(db: Session, code: str, user: User, action: ActionIn) -> GameSession:
    """带重试的动作提交。成功返回已提交的 room；过期/规则错误抛异常。"""
    last_error: Exception | None = None
    for attempt in range(config.ACTION_MAX_RETRIES):
        try:
            return _submit_once(db, code, user, action)
        except OperationalError as exc:
            # 死锁/序列化失败：整事务回滚后重试（请求号保证不重复生效）
            db.rollback()
            last_error = exc
            pgcode = getattr(exc.orig, "pgcode", None)
            if pgcode not in ("40P01", "40001") or attempt == config.ACTION_MAX_RETRIES - 1:
                raise
    raise last_error  # type: ignore[misc]


def _submit_once(db: Session, code: str, user: User, action: ActionIn) -> GameSession:
    room = _get_room_for_update(db, code)
    player = _player_of(room, user.id)
    if player is None:
        raise RuleError("not_in_room", "你不在该房间内")

    # 1) 幂等：同一 request_id 已处理过 -> 重放当前局面，不重复执行
    existing = db.scalar(
        select(GameAction).where(
            GameAction.game_id == room.id,
            GameAction.request_id == action.request_id,
        )
    )
    if existing is not None:
        if existing.actor_slot != player.slot:
            raise RuleError("request_id_conflict", "request_id 已被其他玩家使用")
        db.commit()  # 释放锁；只读重放
        db.refresh(room)
        room.idempotent_replay = True  # type: ignore[attr-defined]
        return room

    # 2) 版本检测：过期意图直接拒绝，不替玩家改目标
    if action.expected_version != room.version:
        db.rollback()  # 释放锁，返回新局面
        raise VersionConflict()

    if room.status != "active":
        raise RuleError("game_not_active", "对局不在进行中")
    if room.active_slot != player.slot:
        raise RuleError("not_your_turn", "还没轮到你的回合")

    # 3) 执行业务规则（先校验后落库，单事务原子提交）
    if action.action_type == "play_card":
        details = _do_play_card(db, room, player, action)
    elif action.action_type == "attack":
        details = _do_attack(db, room, player, action)
    else:
        details = _do_end_turn(db, room, player)

    room.version += 1
    _finish_if_hero_down(db, room, details)
    _add_event(db, room, details)
    db.add(
        GameAction(
            game_id=room.id,
            request_id=action.request_id,
            actor_slot=player.slot,
            action_type=action.action_type,
            payload_json=action.model_dump_json(),
            resulting_version=room.version,
        )
    )
    _refresh_counts(db, room)
    db.commit()
    db.refresh(room)
    room.idempotent_replay = False  # type: ignore[attr-defined]
    return room


# ---------------------------------------------------------------- 规则：出牌

def _do_play_card(db: Session, room: GameSession, actor: GamePlayer,
                  action: ActionIn) -> list[dict]:
    if not action.card_uid:
        raise RuleError("missing_card", "缺少要打出的卡牌")
    card = _hand_card(db, room.id, actor.slot, action.card_uid)
    definition = get_card(card.card_id)
    if actor.energy < definition.cost:
        raise RuleError("not_enough_energy", "能量不足，无法出牌")

    details: list[dict] = [
        {"type": "play_card", "slot": actor.slot, "card_id": card.card_id,
         "name": definition.name, "cost": definition.cost}
    ]

    if definition.kind == "unit":
        actor.energy -= definition.cost
        board_index = _next_zone_index(db, room.id, actor.slot, "board")
        card.zone = "board"
        card.zone_index = board_index
        card.attack = definition.attack
        card.current_health = definition.health
        card.max_health = definition.health
        card.guard = definition.guard
        card.can_attack = False          # 登场回合禁攻
        card.attacks_used = 0
        _reindex_hand(db, room.id, actor.slot)
        details.append({"type": "unit_summoned", "uid": card.uid,
                        "card_id": card.card_id, "guard": definition.guard})
        return details

    # 法术：必须声明合法目标
    target = _resolve_spell_target(db, room, actor, action)
    actor.energy -= definition.cost
    card.zone = "graveyard"
    card.zone_index = _next_zone_index(db, room.id, actor.slot, "graveyard")
    _reindex_hand(db, room.id, actor.slot)
    if target["target_type"] == "hero":
        enemy = _enemy(room, actor.slot)
        _damage_hero(enemy, definition.damage, details)
    else:
        unit = target["unit"]
        _damage_unit(unit, definition.damage, details)
        _sweep_deaths(db, room, details)
    return details


def _resolve_spell_target(db: Session, room: GameSession, actor: GamePlayer,
                          action: ActionIn) -> dict:
    if action.target_type is None:
        raise RuleError("missing_target", "法术必须选择目标")
    enemy_slot = 1 - actor.slot
    # 守卫强制规则对法术同样适用：守卫在场时只能指向守卫，不能绕开打主角
    guards = _enemy_guards(db, room.id, enemy_slot)
    if action.target_type == "hero":
        if guards:
            raise RuleError("guard_required", "敌方有守卫在场，只能选择守卫")
        return {"target_type": "hero"}
    if not action.target_uid:
        raise RuleError("missing_target", "缺少目标单位")
    unit = db.scalar(
        select(CardInstance).where(
            CardInstance.uid == action.target_uid,
            CardInstance.session_id == room.id,
        )
    )
    if unit is None or unit.zone != "board" or unit.owner_slot != enemy_slot:
        raise RuleError("invalid_target", "目标必须是敌方场上单位")
    # 守卫在场时，法术只能指向守卫（guards 已在函数开头查出）
    if guards and unit not in guards:
        raise RuleError("guard_required", "敌方有守卫在场，只能选择守卫")
    return {"target_type": "unit", "unit": unit}


# ---------------------------------------------------------------- 规则：攻击

def _do_attack(db: Session, room: GameSession, actor: GamePlayer,
               action: ActionIn) -> list[dict]:
    if not action.card_uid:
        raise RuleError("missing_attacker", "缺少进攻单位")
    attacker = db.scalar(
        select(CardInstance).where(
            CardInstance.uid == action.card_uid,
            CardInstance.session_id == room.id,
        )
    )
    if (
        attacker is None
        or attacker.zone != "board"
        or attacker.owner_slot != actor.slot
    ):
        raise RuleError("invalid_attacker", "进攻单位必须是你场上的单位")
    if not attacker.can_attack or attacker.attacks_used > 0:
        raise RuleError("cannot_attack", "该单位本回合不能攻击（登场回合或已攻击）")
    if action.target_type is None:
        raise RuleError("missing_target", "攻击必须选择目标")

    enemy_slot = 1 - actor.slot
    guards = _enemy_guards(db, room.id, enemy_slot)
    details: list[dict] = [
        {"type": "attack", "attacker_uid": attacker.uid,
         "attacker_card": attacker.card_id, "target_type": action.target_type}
    ]

    if action.target_type == "hero":
        if guards:
            raise RuleError("guard_required", "守卫在场，只能攻击守卫单位")
        enemy = _enemy(room, actor.slot)
        # 同时结算：单位打英雄，单位自身不受伤
        enemy.health -= attacker.attack or 0
        details.append({"type": "hero_damage", "slot": enemy_slot,
                        "amount": attacker.attack})
    else:
        if not action.target_uid:
            raise RuleError("missing_target", "缺少目标单位")
        target = db.scalar(
            select(CardInstance).where(
                CardInstance.uid == action.target_uid,
                CardInstance.session_id == room.id,
            )
        )
        if target is None or target.zone != "board" or target.owner_slot != enemy_slot:
            raise RuleError("invalid_target", "目标必须是敌方场上单位")
        if guards and target not in guards:
            raise RuleError("guard_required", "守卫在场，只能攻击守卫单位")
        # 互击同时伤害，死亡在统一清扫阶段处理
        atk = attacker.attack or 0
        target.current_health = (target.current_health or 0) - atk
        attacker.current_health = (attacker.current_health or 0) - (target.attack or 0)
        details.append({"type": "clash", "attacker_uid": attacker.uid,
                        "target_uid": target.uid,
                        "attacker_damage": target.attack,
                        "target_damage": atk})
        _sweep_deaths(db, room, details)

    attacker.attacks_used = 1
    attacker.can_attack = False  # 每回合最多一次
    return details


# ---------------------------------------------------------------- 规则：结束回合

def _do_end_turn(db: Session, room: GameSession, actor: GamePlayer) -> list[dict]:
    details: list[dict] = [
        {"type": "end_turn", "slot": actor.slot, "turn_number": room.turn_number}
    ]
    next_slot = 1 - actor.slot
    room.active_slot = next_slot
    room.turn_number += 1
    nxt = _player_by_slot(room, next_slot)
    nxt.energy = config.MAX_ENERGY  # 回合初能量回 3
    # 己方场上单位恢复可攻击（登场时 can_attack=False 的单位此后每回合可攻一次）
    own_units = db.scalars(
        select(CardInstance).where(
            CardInstance.session_id == room.id,
            CardInstance.owner_slot == next_slot,
            CardInstance.zone == "board",
        )
    ).all()
    for unit in own_units:
        unit.can_attack = True
        unit.attacks_used = 0
    details.append({"type": "turn_start", "slot": next_slot,
                    "turn_number": room.turn_number})
    details.extend(_draw_card(db, room, nxt))  # 回合初抽 1（或疲劳）
    _sweep_deaths(db, room, details)  # 疲劳不产生单位死亡，保留统一收尾位置
    return details


# ---------------------------------------------------------------- 公用规则原语

def _draw_card(db: Session, room: GameSession, player: GamePlayer) -> list[dict]:
    """回合初抽 1；牌堆为空则改为失去 1 点生命（疲劳）。"""
    deck_cards = db.scalars(
        select(CardInstance).where(
            CardInstance.session_id == room.id,
            CardInstance.owner_slot == player.slot,
            CardInstance.zone == "deck",
        ).order_by(CardInstance.zone_index)
    ).all()
    if not deck_cards:
        player.health -= 1
        return [{"type": "fatigue", "slot": player.slot, "amount": 1,
                "health": player.health}]
    top = deck_cards[0]
    hand_index = _next_zone_index(db, room.id, player.slot, "hand")
    top.zone = "hand"
    top.zone_index = hand_index
    for remaining in deck_cards[1:]:
        remaining.zone_index -= 1  # 牌堆整体上移，不暴露实体地址给任何客户端
    # 日志不写牌面，防止侧信道泄露暗牌
    return [{"type": "draw", "slot": player.slot}]


def _sweep_deaths(db: Session, room: GameSession, details: list[dict]) -> None:
    """统一移亡：所有受伤结算完成后，一次性把濒死单位送入墓地。"""
    board_units = db.scalars(
        select(CardInstance).where(
            CardInstance.session_id == room.id,
            CardInstance.zone == "board",
        )
    ).all()
    for unit in board_units:
        if (unit.current_health or 0) <= 0:
            unit.zone = "graveyard"
            unit.zone_index = _next_zone_index(
                db, room.id, unit.owner_slot, "graveyard"
            )
            details.append({"type": "unit_died", "uid": unit.uid,
                            "card_id": unit.card_id, "owner_slot": unit.owner_slot})
    for slot in (0, 1):
        _reindex_zone(db, room.id, slot, "board")


def _damage_hero(player: GamePlayer, amount: int, details: list[dict]) -> None:
    player.health -= amount
    details.append({"type": "hero_damage", "slot": player.slot,
                    "amount": amount, "health": player.health})


def _damage_unit(unit: CardInstance, amount: int, details: list[dict]) -> None:
    unit.current_health = (unit.current_health or 0) - amount
    details.append({"type": "unit_damage", "uid": unit.uid,
                    "amount": amount, "health": unit.current_health})


def _finish_if_hero_down(db: Session, room: GameSession,
                         details: list[dict]) -> None:
    """主角生命 <=0 结束；同次双方都 <=0 判平局。"""
    if room.status != "active":
        return
    healths = {p.slot: p.health for p in room.players}
    down = [slot for slot, hp in healths.items() if hp <= 0]
    if not down:
        return
    if len(down) == 2:
        room.winner_slot = -1  # 同次双零为平
        details.append({"type": "game_draw"})
    else:
        winner = 1 - down[0]
        room.winner_slot = winner
        details.append({"type": "game_over", "winner_slot": winner})
    room.status = "finished"
    room.finished_at = datetime.now(timezone.utc)
    # 对局结束：释放该局占用的收藏副本（保留占用来源行，不删除）
    from . import builder

    released = builder.release_occupancies(db, room)
    details.append({"type": "occupancies_released", "count": released})


# ---------------------------------------------------------------- 查询辅助

def _get_room_for_update(db: Session, code: str) -> GameSession:
    room = db.scalar(
        select(GameSession).where(GameSession.code == code).with_for_update()
    )
    if room is None:
        raise RuleError("room_not_found", "房间不存在")
    return room


def _player_of(room: GameSession, user_id: int) -> GamePlayer | None:
    return next((p for p in room.players if p.user_id == user_id), None)


def _player_by_slot(room: GameSession, slot: int) -> GamePlayer:
    player = next((p for p in room.players if p.slot == slot), None)
    assert player is not None
    return player


def _enemy(room: GameSession, slot: int) -> GamePlayer:
    return _player_by_slot(room, 1 - slot)


def _hand_card(db: Session, session_id: int, slot: int, uid: str) -> CardInstance:
    card = db.scalar(
        select(CardInstance).where(
            CardInstance.uid == uid,
            CardInstance.session_id == session_id,
        )
    )
    if card is None or card.zone != "hand" or card.owner_slot != slot:
        raise RuleError("invalid_card", "该卡牌不在你的手牌中")
    return card


def _enemy_guards(db: Session, session_id: int, enemy_slot: int) -> list[CardInstance]:
    return db.scalars(
        select(CardInstance).where(
            CardInstance.session_id == session_id,
            CardInstance.owner_slot == enemy_slot,
            CardInstance.zone == "board",
            CardInstance.guard.is_(True),
            CardInstance.current_health > 0,
        ).order_by(CardInstance.zone_index)
    ).all()


def _next_zone_index(db: Session, session_id: int, slot: int, zone: str) -> int:
    rows = db.scalars(
        select(CardInstance).where(
            CardInstance.session_id == session_id,
            CardInstance.owner_slot == slot,
            CardInstance.zone == zone,
        )
    ).all()
    return max((r.zone_index for r in rows), default=-1) + 1


def _reindex_hand(db: Session, session_id: int, slot: int) -> None:
    _reindex_zone(db, session_id, slot, "hand")


def _reindex_zone(db: Session, session_id: int, slot: int, zone: str) -> None:
    rows = db.scalars(
        select(CardInstance).where(
            CardInstance.session_id == session_id,
            CardInstance.owner_slot == slot,
            CardInstance.zone == zone,
        ).order_by(CardInstance.zone_index, CardInstance.id)
    ).all()
    for idx, row in enumerate(rows):
        row.zone_index = idx


def _refresh_counts(db: Session, room: GameSession) -> None:
    for player in room.players:
        player.hand_size = _count_zone(db, room.id, player.slot, "hand")
        player.deck_size = _count_zone(db, room.id, player.slot, "deck")


def _count_zone(db: Session, session_id: int, slot: int, zone: str) -> int:
    return len(
        db.scalars(
            select(CardInstance).where(
                CardInstance.session_id == session_id,
                CardInstance.owner_slot == slot,
                CardInstance.zone == zone,
            )
        ).all()
    )


def _add_event(db: Session, room: GameSession, details: list[dict]) -> None:
    db.add(
        GameEvent(
            game_id=room.id,
            version=room.version,
            event_json=json.dumps(details, ensure_ascii=False),
        )
    )


# ---------------------------------------------------------------- 状态序列化（视角过滤）

def serialize_room(db: Session, room: GameSession, user: User) -> dict:
    players = sorted(room.players, key=lambda p: p.slot)
    names = {p.slot: db.get(User, p.user_id).username for p in players}
    your_slot = next((p.slot for p in players if p.user_id == user.id), None)
    return {
        "code": room.code,
        "rules_version": room.rules_version,
        "status": room.status,
        "host": names.get(0),
        "guest": names.get(1),
        "host_confirmed": players[0].confirmed if len(players) > 0 else False,
        "guest_confirmed": players[1].confirmed if len(players) > 1 else False,
        "host_loadout_committed": bool(players[0].loadout_id)
        if len(players) > 0 else False,
        "guest_loadout_committed": bool(players[1].loadout_id)
        if len(players) > 1 else False,
        "your_slot": your_slot,
    }


def serialize_state(db: Session, room: GameSession, user: User) -> GameStateOut:
    """按玩家视角序列化：本人手牌带牌面；对方仅手牌数，不含牌面/牌序/暗牌地址。"""
    players = sorted(room.players, key=lambda p: p.slot)
    your_slot = next(p.slot for p in players if p.user_id == user.id)
    viewer_views = []
    for p in players:
        board = db.scalars(
            select(CardInstance).where(
                CardInstance.session_id == room.id,
                CardInstance.owner_slot == p.slot,
                CardInstance.zone == "board",
            ).order_by(CardInstance.zone_index)
        ).all()
        graveyard = db.scalars(
            select(CardInstance).where(
                CardInstance.session_id == room.id,
                CardInstance.owner_slot == p.slot,
                CardInstance.zone == "graveyard",
            ).order_by(CardInstance.zone_index)
        ).all()
        deck_count = _count_zone(db, room.id, p.slot, "deck")
        hand_count = _count_zone(db, room.id, p.slot, "hand")

        board_view = [
            {
                "uid": u.uid,
                "card_id": u.card_id,
                "name": CARD_LIBRARY[u.card_id].name,
                "owner_slot": u.owner_slot,
                "attack": u.attack,
                "current_health": u.current_health,
                "max_health": u.max_health,
                "guard": u.guard,
                "can_attack": u.can_attack,
                "attacks_used": u.attacks_used,
                "zone_index": u.zone_index,
            }
            for u in board
        ]
        graveyard_view = [
            {"uid": u.uid, "card_id": u.card_id,
             "name": CARD_LIBRARY[u.card_id].name, "kind": CARD_LIBRARY[u.card_id].kind}
            for u in graveyard
        ]
        view = {
            "slot": p.slot,
            "username": db.get(User, p.user_id).username,
            "health": p.health,
            "energy": p.energy,
            "deck_count": deck_count,
            "hand_count": hand_count,
            "board": board_view,
            "graveyard": graveyard_view,
            "confirmed": p.confirmed,
            "hand": None,
        }
        if p.slot == your_slot:
            hand = db.scalars(
                select(CardInstance).where(
                    CardInstance.session_id == room.id,
                    CardInstance.owner_slot == p.slot,
                    CardInstance.zone == "hand",
                ).order_by(CardInstance.zone_index)
            ).all()
            view["hand"] = [
                {
                    "uid": h.uid,
                    "card_id": h.card_id,
                    "name": CARD_LIBRARY[h.card_id].name,
                    "kind": CARD_LIBRARY[h.card_id].kind,
                    "cost": CARD_LIBRARY[h.card_id].cost,
                    "attack": CARD_LIBRARY[h.card_id].attack or None,
                    "health": CARD_LIBRARY[h.card_id].health or None,
                    "guard": CARD_LIBRARY[h.card_id].guard,
                    "damage": CARD_LIBRARY[h.card_id].damage or None,
                    "zone_index": h.zone_index,
                }
                for h in hand
            ]
        viewer_views.append(view)

    events = db.scalars(
        select(GameEvent).where(GameEvent.game_id == room.id)
        .order_by(GameEvent.version.desc(), GameEvent.id.desc())
        .limit(MAX_LOG_EVENTS)
    ).all()
    log = []
    for ev in reversed(events):
        log.append({"version": ev.version, "details": json.loads(ev.event_json)})

    return GameStateOut(
        code=room.code,
        rules_version=room.rules_version,
        status=room.status,
        version=room.version,
        turn_number=room.turn_number,
        active_slot=room.active_slot,
        first_player_slot=room.first_player_slot,
        your_slot=your_slot,
        winner_slot=room.winner_slot,
        players=viewer_views,  # type: ignore[arg-type]
        log=log,
        server_time=datetime.now(timezone.utc).isoformat(),
    )
