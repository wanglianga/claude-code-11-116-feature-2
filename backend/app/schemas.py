"""请求/响应 Pydantic 模型。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


# ---------- 账号 ----------
class AuthIn(BaseModel):
    username: str = Field(min_length=2, max_length=32, pattern=r"^[A-Za-z0-9_]+$")
    password: str = Field(min_length=4, max_length=64)


class TokenOut(BaseModel):
    token: str
    user_id: int
    username: str


# ---------- 房间 ----------
class CreateRoomIn(BaseModel):
    rules_version: str


class JoinRoomIn(BaseModel):
    code: str
    rules_version: str


class ConfirmIn(BaseModel):
    rules_version: str


class RoomOut(BaseModel):
    code: str
    rules_version: str
    status: str
    host: str
    guest: str | None
    host_confirmed: bool
    guest_confirmed: bool
    host_loadout_committed: bool = False
    guest_loadout_committed: bool = False
    your_slot: int | None


# ---------- 动作 ----------
ActionType = Literal["play_card", "attack", "end_turn"]
TargetType = Literal["hero", "unit"]


class ActionIn(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_version: int = Field(ge=0)
    action_type: ActionType
    # play_card / attack 指向的手牌或己方单位实体 uid
    card_uid: str | None = None
    # play_card 法术目标 / attack 目标
    target_type: TargetType | None = None
    target_uid: str | None = None  # target_type=unit 时必填


# ---------- 状态视图 ----------
class HandCardView(BaseModel):
    uid: str
    card_id: str
    name: str
    kind: str
    cost: int
    attack: int | None = None
    health: int | None = None
    guard: bool = False
    damage: int | None = None
    zone_index: int


class BoardUnitView(BaseModel):
    uid: str
    card_id: str
    name: str
    owner_slot: int
    attack: int
    current_health: int
    max_health: int
    guard: bool
    can_attack: bool
    attacks_used: int
    zone_index: int


class PlayerView(BaseModel):
    slot: int
    username: str
    health: int
    energy: int
    deck_count: int
    hand_count: int
    board: list[BoardUnitView]
    graveyard: list[dict]
    confirmed: bool
    hand: list[HandCardView] | None = None  # 仅本人视角填充


class GameStateOut(BaseModel):
    code: str
    rules_version: str
    status: str
    version: int
    turn_number: int
    active_slot: int | None
    first_player_slot: int | None
    your_slot: int
    winner_slot: int | None  # -1 表示平局
    players: list[PlayerView]
    log: list[dict]
    # 服务端时间戳，便于客户端长轮询判断
    server_time: str


class ActionError(BaseModel):
    detail: str
    code: str
    current_state: GameStateOut | None = None


# ---------- 构筑台 ----------
Zone = Literal["collection", "main", "side"]


class DraftCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    leader_id: str
    rules_set_id: str


class DraftMetaIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    leader_id: str | None = None
    rules_set_id: str | None = None


class MoveCopyIn(BaseModel):
    copy_seq: int = Field(ge=1)
    target_zone: Zone


class LockCopyIn(BaseModel):
    copy_seq: int = Field(ge=1)
    locked: bool


class ZonesReplaceIn(BaseModel):
    assignments: dict[int, Zone]


class RepairIn(BaseModel):
    budget_ms: int | None = Field(default=None, ge=1, le=10000)


class LoadoutCommitIn(BaseModel):
    draft_id: int
    rules_version: str
