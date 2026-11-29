"""构筑台服务层：收藏发放、草稿、修复建议、出战核验与副本占用。

并发与一致性口径（对题）：
- 出战核验在单事务内 `SELECT ... FOR UPDATE` 锁定该用户全部占用相关行与草稿，
  规则版/领队/全部副本/修订一次核验通过后，才同时写入占用与冻结清单；
  任一核验失败整体回滚，不留下部分占用。
- copy_occupancies 的 (owner_id, copy_seq) 唯一约束兜底：两个并发房间不可能
  重复占用同一副本；同账户不同草稿引用同一“空闲”副本不受影响（草稿不产生占用）。
- 开局后草稿可继续编辑，但已冻结的 FrozenLoadout 不随草稿变化；备牌只冻结在本场
  清单，不在对局中换入。对局结束释放占用但保留来源行（status=released）。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import config
from .builder_rules import Conflict, CopySnap, validate
from .builder_solver import solve
from .collection import (
    CATEGORY_LABELS,
    LEADERS,
    RULE_SETS,
    ZONE_COLLECTION,
    ZONE_MAIN,
    ZONE_SIDE,
    ZONE_LABELS,
    build_seed_copies,
    get_leader,
    get_rule_set,
)
from .models import (
    CollectibleCopy,
    CopyOccupancy,
    Draft,
    DraftEntry,
    FrozenLoadout,
    GameSession,
    RepairSuggestion,
    User,
)

# 修复求解预算取自 config（可环境变量覆盖）；预算结束只标候选与“未证最优”
DEFAULT_REPAIR_BUDGET_MS = config.REPAIR_BUDGET_MS


class BuilderError(Exception):
    def __init__(self, code: str, detail: str, status: int = 422):
        self.code = code
        self.detail = detail
        self.status = status
        super().__init__(detail)


# ============================================================ 收藏发放

def ensure_collection(db: Session, user: User) -> list[CollectibleCopy]:
    """每个账户首次访问构筑台时发放一套完整虚构收藏；幂等。"""
    existing = db.scalars(
        select(CollectibleCopy)
        .where(CollectibleCopy.owner_id == user.id)
        .order_by(CollectibleCopy.seq)
    ).all()
    if existing:
        return existing
    for seed in build_seed_copies():
        db.add(
            CollectibleCopy(
                owner_id=user.id,
                seq=seed.seq,
                name=seed.name,
                categories_json=json.dumps(seed.categories, ensure_ascii=False),
                rarity=seed.rarity,
                battle_card_id=seed.battle_card_id,
                zone=ZONE_COLLECTION,
            )
        )
    db.flush()
    return db.scalars(
        select(CollectibleCopy)
        .where(CollectibleCopy.owner_id == user.id)
        .order_by(CollectibleCopy.seq)
    ).all()


def _copy_snap_from_entry(entry: DraftEntry) -> CopySnap:
    return CopySnap(
        seq=entry.copy_seq,
        name=entry.name,
        categories=tuple(json.loads(entry.categories_json)),
        rarity=entry.rarity,
        zone=entry.zone,
        locked=entry.locked,
        battle_card_id=entry.battle_card_id,
    )


def _snap_from_copy(copy: CollectibleCopy, zone: str, locked: bool) -> CopySnap:
    return CopySnap(
        seq=copy.seq,
        name=copy.name,
        categories=tuple(json.loads(copy.categories_json)),
        rarity=copy.rarity,
        zone=zone,
        locked=locked,
        battle_card_id=copy.battle_card_id,
    )


# ============================================================ 草稿

def _get_owned_draft(db: Session, draft_id: int, user: User) -> Draft:
    draft = db.get(Draft, draft_id)
    if draft is None or draft.owner_id != user.id:
        raise BuilderError("draft_not_found", "草稿不存在", status=404)
    return draft


def create_draft(db: Session, user: User, name: str, leader_id: str,
                 rules_set_id: str) -> Draft:
    if leader_id not in LEADERS:
        raise BuilderError("unknown_leader", "未知领队")
    if rules_set_id not in RULE_SETS:
        raise BuilderError("unknown_rules_set", "未知构筑规则集")
    name = name.strip()
    if not name:
        raise BuilderError("empty_draft_name", "草稿名称不能为空")
    dup = db.scalar(
        select(Draft.id).where(
            Draft.owner_id == user.id, Draft.name == name
        )
    )
    if dup:
        raise BuilderError("draft_name_exists", "同名草稿已存在", status=409)

    copies = ensure_collection(db, user)
    draft = Draft(
        owner_id=user.id,
        name=name,
        leader_id=leader_id,
        rules_set_id=rules_set_id,
        rules_version=config.RULES_VERSION,
    )
    db.add(draft)
    db.flush()
    # 初始：全部副本在收藏区、未锁定
    for copy in copies:
        db.add(
            DraftEntry(
                draft_id=draft.id,
                copy_seq=copy.seq,
                name=copy.name,
                categories_json=copy.categories_json,
                rarity=copy.rarity,
                battle_card_id=copy.battle_card_id,
                zone=ZONE_COLLECTION,
                locked=False,
            )
        )
    db.commit()
    db.refresh(draft)
    return draft


def list_drafts(db: Session, user: User) -> list[Draft]:
    return list(
        db.scalars(
            select(Draft)
            .where(Draft.owner_id == user.id)
            .order_by(Draft.updated_at.desc(), Draft.id)
        ).all()
    )


def get_draft(db: Session, draft_id: int, user: User) -> Draft:
    return _get_owned_draft(db, draft_id, user)


def update_meta(db: Session, draft_id: int, user: User,
                leader_id: str | None, rules_set_id: str | None,
                name: str | None) -> Draft:
    """换领队/规则集只改元数据，副本分区与锁定全部保留（保住原牌组）。"""
    draft = _get_owned_draft(db, draft_id, user)
    if leader_id is not None:
        if leader_id not in LEADERS:
            raise BuilderError("unknown_leader", "未知领队")
        draft.leader_id = leader_id
    if rules_set_id is not None:
        if rules_set_id not in RULE_SETS:
            raise BuilderError("unknown_rules_set", "未知构筑规则集")
        draft.rules_set_id = rules_set_id
    if name is not None:
        name = name.strip()
        if not name:
            raise BuilderError("empty_draft_name", "草稿名称不能为空")
        clash = db.scalar(
            select(Draft.id).where(
                Draft.owner_id == user.id,
                Draft.name == name,
                Draft.id != draft.id,
            )
        )
        if clash:
            raise BuilderError("draft_name_exists", "同名草稿已存在", status=409)
        draft.name = name
    draft.rules_version = config.RULES_VERSION
    db.commit()
    db.refresh(draft)
    return draft


def move_copy(db: Session, draft_id: int, user: User, copy_seq: int,
              target_zone: str) -> Draft:
    """拖牌跨区。锁定副本必须留在当前区，移动锁定牌被拒绝。"""
    if target_zone not in (ZONE_COLLECTION, ZONE_MAIN, ZONE_SIDE):
        raise BuilderError("bad_zone", "非法目标区")
    draft = _get_owned_draft(db, draft_id, user)
    entry = _entry_of(db, draft.id, copy_seq)
    if entry.locked and entry.zone != target_zone:
        raise BuilderError(
            "copy_locked", f"副本 {copy_seq} 已锁定在{ZONE_LABELS[entry.zone]}，不能移动"
        )
    entry.zone = target_zone
    draft.rules_version = config.RULES_VERSION
    db.commit()
    db.refresh(draft)
    return draft


def set_lock(db: Session, draft_id: int, user: User, copy_seq: int,
             locked: bool) -> Draft:
    draft = _get_owned_draft(db, draft_id, user)
    entry = _entry_of(db, draft.id, copy_seq)
    entry.locked = locked
    db.commit()
    db.refresh(draft)
    return draft


def replace_zones(db: Session, draft_id: int, user: User,
                  assignments: dict[int, str]) -> Draft:
    """批量保存草稿（允许不合法）。每个副本必须存在且目标区合法；锁定牌不可改区。"""
    draft = _get_owned_draft(db, draft_id, user)
    entries = {e.copy_seq: e for e in draft.entries}
    unknown = [s for s in assignments if s not in entries]
    if unknown:
        raise BuilderError("unknown_copy", f"未知副本号：{sorted(unknown)}")
    bad_zone = [z for z in assignments.values()
                if z not in (ZONE_COLLECTION, ZONE_MAIN, ZONE_SIDE)]
    if bad_zone:
        raise BuilderError("bad_zone", "非法目标区")
    for seq, zone in assignments.items():
        entry = entries[seq]
        if entry.locked and entry.zone != zone:
            raise BuilderError(
                "copy_locked",
                f"副本 {seq} 已锁定在{ZONE_LABELS[entry.zone]}，不能改区",
            )
    for seq, zone in assignments.items():
        entries[seq].zone = zone
    draft.rules_version = config.RULES_VERSION
    db.commit()
    db.refresh(draft)
    return draft


def _entry_of(db: Session, draft_id: int, copy_seq: int) -> DraftEntry:
    entry = db.scalar(
        select(DraftEntry).where(
            DraftEntry.draft_id == draft_id,
            DraftEntry.copy_seq == copy_seq,
        )
    )
    if entry is None:
        raise BuilderError("unknown_copy", f"未知副本号：{copy_seq}", status=404)
    return entry


# ============================================================ 冲突与快照

def draft_snapshot(db: Session, draft: Draft) -> list[CopySnap]:
    return [_copy_snap_from_entry(e) for e in sorted(draft.entries,
                                                     key=lambda e: e.copy_seq)]


def draft_conflicts(db: Session, draft: Draft) -> list[Conflict]:
    snaps = draft_snapshot(db, draft)
    leader = get_leader(draft.leader_id)
    rules = get_rule_set(draft.rules_set_id)
    return validate(snaps, leader, rules)


def draft_fingerprint(draft: Draft) -> str:
    """草稿内容指纹：分区 + 锁定 + 领队 + 规则集；建议确认时据此检测失效。"""
    payload = [
        draft.leader_id,
        draft.rules_set_id,
        [
            (e.copy_seq, e.zone, e.locked)
            for e in sorted(draft.entries, key=lambda e: e.copy_seq)
        ],
    ]
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ============================================================ 修复建议

def generate_repair(db: Session, draft_id: int, user: User,
                    budget_ms: int | None = None) -> RepairSuggestion:
    # 锁定相关行，避免“求解中草稿被另一请求改动”导致建议与原稿不一致
    draft = _get_owned_draft_for_update(db, draft_id, user)
    snaps = draft_snapshot(db, draft)
    leader = get_leader(draft.leader_id)
    rules = get_rule_set(draft.rules_set_id)
    budget = budget_ms or DEFAULT_REPAIR_BUDGET_MS

    result = solve(snaps, leader, rules, budget_ms=budget)
    suggestion = RepairSuggestion(
        draft_id=draft.id,
        owner_id=user.id,
        leader_id=draft.leader_id,
        rules_set_id=draft.rules_set_id,
        draft_fingerprint=draft_fingerprint(draft),
        status="open",
        optimality=result.status,
        total_changes=result.total_changes,
        added_rarity_sum=result.added_rarity_sum,
        assignment_json=json.dumps(
            result.assignment or {}, ensure_ascii=False, sort_keys=True
        ),
        explanation_json=json.dumps(
            result.explanation, ensure_ascii=False
        ),
        budget_ms=budget,
        elapsed_ms=result.elapsed_ms,
    )
    db.add(suggestion)
    db.commit()
    db.refresh(suggestion)
    return suggestion


def confirm_repair(db: Session, draft_id: int, suggestion_id: int,
                   user: User) -> Draft:
    """确认建议：先核验建议未失效（求解中领队/草稿变化），再应用；原稿在确认前不动。"""
    draft = _get_owned_draft_for_update(db, draft_id, user)
    suggestion = db.get(RepairSuggestion, suggestion_id)
    if (suggestion is None or suggestion.draft_id != draft.id
            or suggestion.owner_id != user.id):
        raise BuilderError("suggestion_not_found", "建议不存在", status=404)
    if suggestion.status != "open":
        raise BuilderError("suggestion_closed", "该建议已确认或已作废")
    # 旧建议检查：领队/规则集/草稿内容任一变化即拒绝，要求基于当前稿重新求解
    if suggestion.leader_id != draft.leader_id or \
            suggestion.rules_set_id != draft.rules_set_id or \
            suggestion.draft_fingerprint != draft_fingerprint(draft):
        suggestion.status = "stale"
        db.commit()
        raise BuilderError(
            "suggestion_stale",
            "建议基于旧领队/旧草稿生成，原稿已变化，请重新生成修复建议",
            status=409,
        )
    assignment_raw = json.loads(suggestion.assignment_json)
    if not assignment_raw:
        raise BuilderError("no_feasible_assignment", "没有可应用的可行分配")
    # JSON 往返后键为字符串，统一转回副本号整数
    assignment = {int(seq): zone for seq, zone in assignment_raw.items()}

    # 应用前再跑一次完整规则核验，确保落库的一定是合法稿
    leader = get_leader(draft.leader_id)
    rules = get_rule_set(draft.rules_set_id)
    entries = {e.copy_seq: e for e in draft.entries}
    if set(assignment) != set(entries):
        suggestion.status = "stale"
        db.commit()
        raise BuilderError("suggestion_stale", "建议覆盖的副本集合与当前草稿不一致",
                           status=409)
    for seq, zone in assignment.items():
        entry = entries[seq]
        if entry.locked and entry.zone != zone:
            suggestion.status = "stale"
            db.commit()
            raise BuilderError("suggestion_stale",
                               "建议试图移动锁定副本，已作废", status=409)
    target_snaps = [
        CopySnap(
            seq=e.copy_seq, name=e.name,
            categories=tuple(json.loads(e.categories_json)),
            rarity=e.rarity, zone=assignment[e.copy_seq], locked=e.locked,
            battle_card_id=e.battle_card_id,
        )
        for e in draft.entries
    ]
    if validate(target_snaps, leader, rules):
        suggestion.status = "stale"
        db.commit()
        raise BuilderError("suggestion_not_legal", "建议分配未通过最终规则核验",
                           status=409)

    for seq, zone in assignment.items():
        entries[seq].zone = zone
    suggestion.status = "applied"
    draft.rules_version = config.RULES_VERSION
    db.commit()
    db.refresh(draft)
    return draft


def _get_owned_draft_for_update(db: Session, draft_id: int,
                                user: User) -> Draft:
    draft = db.scalar(
        select(Draft)
        .where(Draft.id == draft_id, Draft.owner_id == user.id)
        .with_for_update()
    )
    if draft is None:
        raise BuilderError("draft_not_found", "草稿不存在", status=404)
    return draft


# ============================================================ 出战核验与占用

def commit_loadout(db: Session, code: str, user: User, draft_id: int,
                   rules_version: str) -> FrozenLoadout:
    """正式出战：单事务原子核验，全部通过才同时占用副本并冻结主备清单。

    核验项：规则版、房间状态与成员身份、领队/规则集存在、草稿归属、
    全部副本身份与收藏一致、完整构筑规则、副本未被其他局占用。
    """
    # 1) 锁房间行，串行化同房确认
    room = db.scalar(
        select(GameSession).where(GameSession.code == code).with_for_update()
    )
    if room is None:
        raise BuilderError("room_not_found", "房间不存在", status=404)
    if rules_version != room.rules_version or rules_version != config.RULES_VERSION:
        raise BuilderError("rules_version_mismatch",
                           "规则版与房间或服务端不一致")
    player = next((p for p in room.players if p.user_id == user.id), None)
    if player is None:
        raise BuilderError("not_in_room", "你不在该房间内", status=403)
    if player.loadout_id is not None:
        raise BuilderError("loadout_committed", "你已提交出战清单，不能重复占用")
    if room.status != "lobby":
        raise BuilderError("room_not_open", "房间已开局，不能再提交清单")

    # 2) 锁草稿行（与构筑台编辑互斥）
    draft = db.scalar(
        select(Draft)
        .where(Draft.id == draft_id, Draft.owner_id == user.id)
        .with_for_update()
    )
    if draft is None:
        raise BuilderError("draft_not_found", "草稿不存在", status=404)
    if draft.rules_version != config.RULES_VERSION:
        raise BuilderError("rules_version_mismatch", "草稿规则版已过期，请重新保存")

    leader = get_leader(draft.leader_id)
    rules = get_rule_set(draft.rules_set_id)
    entries = sorted(draft.entries, key=lambda e: e.copy_seq)

    # 3) 副本身份核验：草稿每张副本必须与本人收藏完全一致
    collection = {
        c.seq: c
        for c in ensure_collection(db, user)
    }
    if {e.copy_seq for e in entries} != set(collection):
        raise BuilderError("copy_identity_mismatch", "草稿副本集合与收藏不一致")
    for e in entries:
        c = collection[e.copy_seq]
        if (c.name != e.name or c.categories_json != e.categories_json
                or c.rarity != e.rarity
                or c.battle_card_id != e.battle_card_id):
            raise BuilderError("copy_identity_mismatch",
                               f"副本 {e.copy_seq} 牌面与收藏不一致")

    # 4) 完整构筑规则核验（主/备张数、同名、类别上限、领队、条件规则、锁定一致）
    snaps = [_copy_snap_from_entry(e) for e in entries]
    conflicts = validate(snaps, leader, rules)
    if conflicts:
        raise BuilderError(
            "loadout_not_legal",
            "清单不合法：" + "；".join(cf.message for cf in conflicts),
        )

    # 5) 占用核验：主备区副本当前不得被其他进行中的局占用
    deck_seqs = [e.copy_seq for e in entries
                 if e.zone in (ZONE_MAIN, ZONE_SIDE)]
    active = db.scalars(
        select(CopyOccupancy)
        .where(
            CopyOccupancy.owner_id == user.id,
            CopyOccupancy.copy_seq.in_(deck_seqs),
            CopyOccupancy.status == "active",
        )
        .with_for_update()
    ).all()
    if active:
        busy = sorted(o.copy_seq for o in active)
        raise BuilderError(
            "copies_busy",
            f"副本 {busy} 正被另一局占用，无法重复出战",
            status=409,
        )

    # 6) 全部通过：同事务写冻结清单 + 占用（失败整体回滚，无部分占用）
    cards_payload = [
        {
            "seq": e.copy_seq,
            "name": e.name,
            "categories": json.loads(e.categories_json),
            "rarity": e.rarity,
            "battle_card_id": e.battle_card_id,
            "zone": e.zone,
        }
        for e in entries
        if e.zone in (ZONE_MAIN, ZONE_SIDE)
    ]
    loadout = FrozenLoadout(
        game_id=room.id,
        owner_id=user.id,
        leader_id=draft.leader_id,
        rules_set_id=draft.rules_set_id,
        rules_version=config.RULES_VERSION,
        cards_json=json.dumps(cards_payload, ensure_ascii=False),
    )
    db.add(loadout)
    db.flush()
    for e in entries:
        if e.zone in (ZONE_MAIN, ZONE_SIDE):
            db.add(
                CopyOccupancy(
                    owner_id=user.id,
                    copy_seq=e.copy_seq,
                    game_id=room.id,
                    status="active",
                    zone=e.zone,
                )
            )
    player.loadout_id = loadout.id
    try:
        db.commit()
    except IntegrityError as exc:
        # 部分唯一索引兜底：两个并发房间抢同一副本，后到者整体回滚
        db.rollback()
        raise BuilderError(
            "copies_busy",
            "副本正被另一并发开局占用，本次出战已整体回滚，无部分占用",
            status=409,
        ) from exc
    db.refresh(loadout)
    return loadout


def release_occupancies(db: Session, room: GameSession) -> int:
    """对局结束：释放占用但保留来源行。返回释放条数。"""
    rows = db.scalars(
        select(CopyOccupancy)
        .where(
            CopyOccupancy.game_id == room.id,
            CopyOccupancy.status == "active",
        )
        .with_for_update()
    ).all()
    now = datetime.now(timezone.utc)
    for row in rows:
        row.status = "released"
        row.released_at = now
    db.flush()
    return len(rows)


# ============================================================ 序列化

def serialize_collection(copies: list[CollectibleCopy],
                         occupancies: dict[int, str] | None = None) -> list[dict]:
    out = []
    for c in sorted(copies, key=lambda c: c.seq):
        cats = json.loads(c.categories_json)
        out.append({
            "seq": c.seq,
            "name": c.name,
            "categories": cats,
            "category_labels": [CATEGORY_LABELS.get(x, x) for x in cats],
            "rarity": c.rarity,
            "battle_card_id": c.battle_card_id,
            "collection_zone": c.zone,
            "occupied_by_game": (occupancies or {}).get(c.seq),
        })
    return out


def serialize_draft(db: Session, draft: Draft) -> dict:
    entries = sorted(draft.entries, key=lambda e: e.copy_seq)
    conflicts = validate(
        [_copy_snap_from_entry(e) for e in entries],
        get_leader(draft.leader_id),
        get_rule_set(draft.rules_set_id),
    )
    # 该副本是否被进行中的局占用（同账户多草稿可见同一占用状态）
    seqs = [e.copy_seq for e in entries]
    busy_rows = db.scalars(
        select(CopyOccupancy)
        .where(
            CopyOccupancy.owner_id == draft.owner_id,
            CopyOccupancy.copy_seq.in_(seqs),
            CopyOccupancy.status == "active",
        )
    ).all() if seqs else []
    busy = {r.copy_seq: r.game_id for r in busy_rows}

    return {
        "id": draft.id,
        "name": draft.name,
        "leader_id": draft.leader_id,
        "leader_name": get_leader(draft.leader_id).name,
        "rules_set_id": draft.rules_set_id,
        "rules_set_name": get_rule_set(draft.rules_set_id).name,
        "rules_version": draft.rules_version,
        "updated_at": draft.updated_at.isoformat() if draft.updated_at else None,
        "entries": [
            {
                "seq": e.copy_seq,
                "name": e.name,
                "categories": json.loads(e.categories_json),
                "category_labels": [
                    CATEGORY_LABELS.get(x, x) for x in json.loads(e.categories_json)
                ],
                "rarity": e.rarity,
                "battle_card_id": e.battle_card_id,
                "zone": e.zone,
                "locked": e.locked,
                "occupied_game_id": busy.get(e.copy_seq),
            }
            for e in entries
        ],
        "conflicts": [
            {
                "code": cf.code,
                "message": cf.message,
                "related_seqs": list(cf.related_seqs),
                "category": cf.category,
                "name": cf.name,
            }
            for cf in conflicts
        ],
        "legal": not conflicts,
    }


def serialize_suggestion(suggestion: RepairSuggestion) -> dict:
    return {
        "id": suggestion.id,
        "draft_id": suggestion.draft_id,
        "leader_id": suggestion.leader_id,
        "rules_set_id": suggestion.rules_set_id,
        "status": suggestion.status,
        "optimality": suggestion.optimality,
        # optimal（已证最优）与 infeasible（两路跑完已证无解）都是定论；
        # candidate/budget_exhausted 才是预算结束的“未证”状态
        "proven_optimal": suggestion.optimality in ("optimal", "infeasible"),
        "total_changes": suggestion.total_changes,
        "added_rarity_sum": suggestion.added_rarity_sum,
        "budget_ms": suggestion.budget_ms,
        "elapsed_ms": suggestion.elapsed_ms,
        "assignment": json.loads(suggestion.assignment_json),
        "explanation": json.loads(suggestion.explanation_json),
    }
