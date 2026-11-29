"""构筑台路由：收藏、草稿（三区拖拽/锁定/批量保存）、冲突定位、修复建议与出战占用。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import builder, config
from ..collection import LEADERS, RULE_SETS, CATEGORY_LABELS
from ..database import get_db
from ..models import CopyOccupancy, FrozenLoadout, GameSession, User
from ..schemas import (
    DraftCreateIn,
    DraftMetaIn,
    LoadoutCommitIn,
    LockCopyIn,
    MoveCopyIn,
    RepairIn,
    ZonesReplaceIn,
)
from .auth import current_user

router = APIRouter(prefix="/api/builder", tags=["builder"])


def _raise(exc: builder.BuilderError) -> None:
    raise HTTPException(
        status_code=exc.status,
        detail={"code": exc.code, "message": exc.detail},
    )


def _active_occupancy_map(db: Session, user_id: int) -> dict[int, int]:
    rows = db.scalars(
        select(CopyOccupancy).where(
            CopyOccupancy.owner_id == user_id,
            CopyOccupancy.status == "active",
        )
    ).all()
    return {r.copy_seq: r.game_id for r in rows}


# ---------------------------------------------------------------- 元数据与收藏

@router.get("/meta")
def meta() -> dict:
    return {
        "rules_version": config.RULES_VERSION,
        "categories": [
            {"code": code, "label": CATEGORY_LABELS[code]}
            for code in CATEGORY_LABELS
        ],
        "leaders": [
            {
                "leader_id": ld.leader_id,
                "name": ld.name,
                "allowed_categories": sorted(ld.allowed_categories),
                "text": ld.text,
            }
            for ld in LEADERS.values()
        ],
        "rule_sets": [
            {
                "rules_set_id": rs.rules_set_id,
                "name": rs.name,
                "main_size": rs.main_size,
                "side_size": rs.side_size,
                "same_name_limit": rs.same_name_limit,
                "main_category_caps": rs.main_category_caps,
                "conditions": [
                    {"if_category": c.if_category,
                     "then_category": c.then_category, "k": c.k}
                    for c in rs.conditions
                ],
            }
            for rs in RULE_SETS.values()
        ],
    }


@router.get("/collection")
def get_collection(db: Session = Depends(get_db),
                   user: User = Depends(current_user)) -> dict:
    copies = builder.ensure_collection(db, user)
    db.commit()  # 首次发放落库
    busy = _active_occupancy_map(db, user.id)
    return {
        "rules_version": config.RULES_VERSION,
        "copies": builder.serialize_collection(copies, busy),
    }


# ---------------------------------------------------------------- 草稿

@router.post("/drafts")
def create_draft(body: DraftCreateIn,
                 db: Session = Depends(get_db),
                 user: User = Depends(current_user)) -> dict:
    try:
        draft = builder.create_draft(
            db, user, body.name, body.leader_id, body.rules_set_id
        )
    except builder.BuilderError as exc:
        _raise(exc)
    return builder.serialize_draft(db, draft)


@router.get("/drafts")
def list_drafts(db: Session = Depends(get_db),
                user: User = Depends(current_user)) -> dict:
    drafts = builder.list_drafts(db, user)
    return {"drafts": [
        {
            "id": d.id,
            "name": d.name,
            "leader_id": d.leader_id,
            "rules_set_id": d.rules_set_id,
            "legal": not builder.draft_conflicts(db, d),
            "updated_at": d.updated_at.isoformat() if d.updated_at else None,
        }
        for d in drafts
    ]}


@router.get("/drafts/{draft_id}")
def get_draft(draft_id: int,
              db: Session = Depends(get_db),
              user: User = Depends(current_user)) -> dict:
    try:
        draft = builder.get_draft(db, draft_id, user)
    except builder.BuilderError as exc:
        _raise(exc)
    return builder.serialize_draft(db, draft)


@router.patch("/drafts/{draft_id}")
def update_draft(draft_id: int, body: DraftMetaIn,
                 db: Session = Depends(get_db),
                 user: User = Depends(current_user)) -> dict:
    try:
        draft = builder.update_meta(
            db, draft_id, user, body.leader_id, body.rules_set_id, body.name
        )
    except builder.BuilderError as exc:
        _raise(exc)
    return builder.serialize_draft(db, draft)


@router.post("/drafts/{draft_id}/move")
def move_copy(draft_id: int, body: MoveCopyIn,
              db: Session = Depends(get_db),
              user: User = Depends(current_user)) -> dict:
    try:
        draft = builder.move_copy(
            db, draft_id, user, body.copy_seq, body.target_zone
        )
    except builder.BuilderError as exc:
        _raise(exc)
    return builder.serialize_draft(db, draft)


@router.post("/drafts/{draft_id}/lock")
def lock_copy(draft_id: int, body: LockCopyIn,
              db: Session = Depends(get_db),
              user: User = Depends(current_user)) -> dict:
    try:
        draft = builder.set_lock(
            db, draft_id, user, body.copy_seq, body.locked
        )
    except builder.BuilderError as exc:
        _raise(exc)
    return builder.serialize_draft(db, draft)


@router.put("/drafts/{draft_id}/zones")
def replace_zones(draft_id: int, body: ZonesReplaceIn,
                  db: Session = Depends(get_db),
                  user: User = Depends(current_user)) -> dict:
    try:
        draft = builder.replace_zones(
            db, draft_id, user, dict(body.assignments)
        )
    except builder.BuilderError as exc:
        _raise(exc)
    return builder.serialize_draft(db, draft)


@router.get("/drafts/{draft_id}/conflicts")
def get_conflicts(draft_id: int,
                  db: Session = Depends(get_db),
                  user: User = Depends(current_user)) -> dict:
    try:
        draft = builder.get_draft(db, draft_id, user)
    except builder.BuilderError as exc:
        _raise(exc)
    conflicts = builder.draft_conflicts(db, draft)
    return {
        "draft_id": draft.id,
        "legal": not conflicts,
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
    }


# ---------------------------------------------------------------- 修复建议

@router.post("/drafts/{draft_id}/repair")
def repair(draft_id: int, body: RepairIn,
           db: Session = Depends(get_db),
           user: User = Depends(current_user)) -> dict:
    try:
        suggestion = builder.generate_repair(
            db, draft_id, user, body.budget_ms
        )
    except builder.BuilderError as exc:
        _raise(exc)
    return builder.serialize_suggestion(suggestion)


@router.get("/suggestions/{suggestion_id}")
def get_suggestion(suggestion_id: int,
                   db: Session = Depends(get_db),
                   user: User = Depends(current_user)) -> dict:
    from ..models import RepairSuggestion

    suggestion = db.get(RepairSuggestion, suggestion_id)
    if suggestion is None or suggestion.owner_id != user.id:
        raise HTTPException(status_code=404,
                            detail={"code": "suggestion_not_found",
                                    "message": "建议不存在"})
    return builder.serialize_suggestion(suggestion)


@router.post("/drafts/{draft_id}/suggestions/{suggestion_id}/confirm")
def confirm_suggestion(draft_id: int, suggestion_id: int,
                       db: Session = Depends(get_db),
                       user: User = Depends(current_user)) -> dict:
    try:
        draft = builder.confirm_repair(
            db, draft_id, suggestion_id, user
        )
    except builder.BuilderError as exc:
        _raise(exc)
    return builder.serialize_draft(db, draft)


# ---------------------------------------------------------------- 出战占用

@router.post("/rooms/{code}/loadout")
def commit_loadout(code: str, body: LoadoutCommitIn,
                   db: Session = Depends(get_db),
                   user: User = Depends(current_user)) -> dict:
    try:
        loadout = builder.commit_loadout(
            db, code.upper(), user, body.draft_id, body.rules_version
        )
    except builder.BuilderError as exc:
        db.rollback()
        _raise(exc)
    return _serialize_loadout(db, loadout)


@router.get("/rooms/{code}/loadout")
def my_loadout(code: str,
               db: Session = Depends(get_db),
               user: User = Depends(current_user)) -> dict:
    room = db.scalar(select(GameSession).where(GameSession.code == code.upper()))
    if room is None:
        raise HTTPException(status_code=404,
                            detail={"code": "room_not_found", "message": "房间不存在"})
    player = next((p for p in room.players if p.user_id == user.id), None)
    if player is None:
        raise HTTPException(status_code=403,
                            detail={"code": "not_in_room", "message": "你不在该房间内"})
    if player.loadout_id is None:
        return {"committed": False}
    loadout = db.get(FrozenLoadout, player.loadout_id)
    return _serialize_loadout(db, loadout, committed=True)


def _serialize_loadout(db: Session, loadout: FrozenLoadout,
                       committed: bool = True) -> dict:
    import json

    return {
        "committed": committed,
        "id": loadout.id,
        "game_id": loadout.game_id,
        "leader_id": loadout.leader_id,
        "rules_set_id": loadout.rules_set_id,
        "rules_version": loadout.rules_version,
        "cards": json.loads(loadout.cards_json),
        "created_at": loadout.created_at.isoformat() if loadout.created_at else None,
    }
