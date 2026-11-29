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
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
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
    # 是否 是否已在房间内确认规则版
    confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 出战核验通过后冻结的构筑清单 id；开局后改草稿不影响此引用
    loadout_id: Mapped[int | None] = mapped_column(
        ForeignKey("frozen_loadouts.id"), nullable=True
    )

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
    # 构筑来源：该实体由收藏的哪张副本（copy_seq）发出；备牌不实例化，故仅主牌有值
    source_copy_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)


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


# ============================================================
# 构筑台域：有限收藏、草稿（主牌/备牌/收藏三区 + 锁定）、修复建议、占用
# ============================================================

class CollectibleCopy(Base):
    """有限收藏中的一张具体副本：全库唯一副本号 seq，带牌名、类别与稀有度。

    每个用户独立拥有一套相同构成的收藏（演示用），用 owner_id 区分；
    一张副本在任一时刻只能处于一个区（collection/main/side），不能同时占两个位置。
    """

    __tablename__ = "collectible_copies"
    __table_args__ = (
        UniqueConstraint("owner_id", "seq", name="uq_owner_copy_seq"),
        CheckConstraint(
            "zone in ('collection','main','side')", name="ck_copy_zone"
        ),
        CheckConstraint("rarity >= 0", name="ck_copy_rarity_nonneg"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # 副本号：同账户内唯一，裁决并列时按副本号排序的目标区序列比较
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    # 类别集合，JSON 数组，如 ["red","blue"]；多标签对所有类别分别计数
    categories_json: Mapped[str] = mapped_column(String(128), nullable=False)
    rarity: Mapped[int] = mapped_column(Integer, nullable=False)
    # 进入对战后映射到 cards.py 的牌面 id
    battle_card_id: Mapped[str] = mapped_column(String(32), nullable=False)
    zone: Mapped[str] = mapped_column(String(16), nullable=False, default="collection")


class Draft(Base):
    """一份构筑草稿：绑定领队与规则集，可保存不合法状态。

    换领队后草稿保留（含全部副本分区与锁定），由修复建议在可用收藏内重新分配。
    """

    __tablename__ = "drafts"
    __table_args__ = (
        UniqueConstraint("owner_id", "name", name="uq_owner_draft_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    leader_id: Mapped[str] = mapped_column(String(32), nullable=False)
    rules_set_id: Mapped[str] = mapped_column(String(32), nullable=False)
    # 草稿保存时的规则版，出战时与服务端当前规则版强校验
    rules_version: Mapped[str] = mapped_column(String(16), nullable=False)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    entries: Mapped[list["DraftEntry"]] = relationship(
        back_populates="draft",
        cascade="all, delete-orphan",
        order_by="DraftEntry.copy_seq",
    )


class DraftEntry(Base):
    """草稿内一张副本的分区与锁定状态。锁定 = 必须留在当前区。"""

    __tablename__ = "draft_entries"
    __table_args__ = (
        UniqueConstraint("draft_id", "copy_seq", name="uq_draft_copy"),
        CheckConstraint(
            "zone in ('collection','main','side')", name="ck_draft_entry_zone"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    draft_id: Mapped[int] = mapped_column(
        ForeignKey("drafts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # 冗余副本号/牌名/类别/稀有度，便于无外键级联的独立草稿与求解器快照
    copy_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    categories_json: Mapped[str] = mapped_column(String(128), nullable=False)
    rarity: Mapped[int] = mapped_column(Integer, nullable=False)
    battle_card_id: Mapped[str] = mapped_column(String(32), nullable=False)
    zone: Mapped[str] = mapped_column(String(16), nullable=False)
    locked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    draft: Mapped[Draft] = relationship(back_populates="entries")


class RepairSuggestion(Base):
    """一次修复计算的结果快照；确认前原稿不动，确认时再核验未失效。"""

    __tablename__ = "repair_suggestions"

    id: Mapped[int] = mapped_column(primary_key=True)
    draft_id: Mapped[int] = mapped_column(
        ForeignKey("drafts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # 生成建议时的领队/规则集/草稿更新时间指纹，确认时检测“求解中领队变化”等失效
    leader_id: Mapped[str] = mapped_column(String(32), nullable=False)
    rules_set_id: Mapped[str] = mapped_column(String(32), nullable=False)
    draft_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    # optimal=已证最优 / candidate=预算结束仅可行候选 / infeasible=已证无解
    optimality: Mapped[str] = mapped_column(String(16), nullable=False)
    total_changes: Mapped[int] = mapped_column(Integer, nullable=False)
    added_rarity_sum: Mapped[int] = mapped_column(Integer, nullable=False)
    # 完整目标分配：{seq: zone}，以及分步解释
    assignment_json: Mapped[str] = mapped_column(String, nullable=False)
    explanation_json: Mapped[str] = mapped_column(String, nullable=False, default="[]")
    budget_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    elapsed_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )


class CopyOccupancy(Base):
    """副本被某一局占用的记录。

    对局结束前持有；另一并发开局不得重复占用同一副本；同账户不同草稿仍可引用
    同一空闲副本（占用只在正式出战原子核验时产生）。对局结束释放但保留来源行。
    """

    __tablename__ = "copy_occupancies"
    __table_args__ = (
        # 仅“进行中(active)”占用互斥；released 来源行保留且不阻塞副本再次出战
        Index(
            "uq_owner_seq_active",
            "owner_id",
            "copy_seq",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index("ix_occupancy_game", "game_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    copy_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    game_id: Mapped[int] = mapped_column(
        ForeignKey("game_sessions.id", ondelete="CASCADE"), nullable=False
    )
    # active=对局进行中占用；released=对局结束已释放但保留来源
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    zone: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
    released_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class FrozenLoadout(Base):
    """出战核验通过后冻结的主牌/备牌清单；开局后草稿再改不影响此快照。"""

    __tablename__ = "frozen_loadouts"

    id: Mapped[int] = mapped_column(primary_key=True)
    game_id: Mapped[int] = mapped_column(
        ForeignKey("game_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    leader_id: Mapped[str] = mapped_column(String(32), nullable=False)
    rules_set_id: Mapped[str] = mapped_column(String(32), nullable=False)
    rules_version: Mapped[str] = mapped_column(String(16), nullable=False)
    # [{seq, name, categories, rarity, battle_card_id, zone}, ...]
    cards_json: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
