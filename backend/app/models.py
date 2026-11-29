"""SQLAlchemy 模型。

设计要点：
- card_instances 是每局独立的卡牌实体（带唯一 uid），任何动作都核对实体身份、
  所属玩家与所在区域，杜绝“两页抢出同牌”。
- games.version 是局面版本号，每次成功动作 +1；客户端提交 expected_version 做乐观检测。
- game_actions 记录 (game_id, request_id) 唯一约束，保证请求号幂等。
- 暗牌（deck/hand）以行存库，但状态接口只对本人返回手牌牌面，对对手只返回数量。
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class GameSession(Base):
    """一个房间/一局牌的生命周期。"""

    __tablename__ = "game_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(16), unique=True, nullable=False, index=True)
    rules_version: Mapped[str] = mapped_column(String(16), nullable=False)
    # lobby(建房待加入/确认) -> active -> finished
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="lobby")
    host_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    # 双方确认后由系统决定先后手：0=房主先手，1=客方先手
    first_player_slot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    active_slot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    turn_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 局面版本号：任何成功动作后 +1
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    winner_slot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 平局时双方主角同归于尽，winner_slot 置 -1
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    players: Mapped[list["GamePlayer"]] = relationship(
        back_populates="session",
        order_by="GamePlayer.slot",
        cascade="all, delete-orphan",
    )


class GamePlayer(Base):
    __tablename__ = "game_players"
    __table_args__ = (
        UniqueConstraint("session_id", "slot", name="uq_player_slot"),
        UniqueConstraint("session_id", "user_id", name="uq_session_user"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("game_sessions.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    slot: Mapped[int] = mapped_column(Integer, nullable=False)  # 0 或 1
    health: Mapped[int] = mapped_column(Integer, nullable=False, default=6)
    energy: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 牌库内实体的下一个抽取位置（实体本身用 deck_index 维护顺序）
    deck_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    hand_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 是否已在房间内确认规则版
    confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    session: Mapped[GameSession] = relationship(back_populates="players")


class CardInstance(Base):
    """每局内的一张具体卡牌实体。uid 不暴露给对手视角。"""

    __tablename__ = "card_instances"
    __table_args__ = (
        CheckConstraint(
            "zone in ('deck','hand','board','graveyard')", name="ck_card_zone"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    uid: Mapped[str] = mapped_column(String(36), unique=True, nullable=False, index=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("game_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    owner_slot: Mapped[int] = mapped_column(Integer, nullable=False)
    # 卡牌定义 id（对应 cards.py 中的静态牌库）
    card_id: Mapped[str] = mapped_column(String(32), nullable=False)
    zone: Mapped[str] = mapped_column(String(16), nullable=False)
    # deck 中的顺序（0 = 牌堆顶）；hand/board/graveyard 内排序与展示用
    zone_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 单位专属状态
    attack: Mapped[int | None] = mapped_column(Integer, nullable=True)
    current_health: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_health: Mapped[int | None] = mapped_column(Integer, nullable=True)
    guard: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    can_attack: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    attacks_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class GameAction(Base):
    """已提交动作流水：request_id 唯一约束实现幂等重放。"""

    __tablename__ = "game_actions"
    __table_args__ = (
        UniqueConstraint("game_id", "request_id", name="uq_game_request"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    game_id: Mapped[int] = mapped_column(
        ForeignKey("game_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_slot: Mapped[int] = mapped_column(Integer, nullable=False)
    action_type: Mapped[str] = mapped_column(String(24), nullable=False)
    payload_json: Mapped[str] = mapped_column(String, nullable=False, default="{}")
    # 动作执行成功后的局面版本（即 games.version 新值）
    resulting_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class GameEvent(Base):
    """按版本顺序追加的公开事件，驱动双方场面同步与战报日志。"""

    __tablename__ = "game_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    game_id: Mapped[int] = mapped_column(
        ForeignKey("game_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    event_json: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
