"""房间与对局路由。"""
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config, engine
from ..database import SessionLocal, get_db
from ..models import GameSession, User
from ..schemas import (
    ActionIn,
    ConfirmIn,
    CreateRoomIn,
    GameStateOut,
    JoinRoomIn,
    RoomOut,
)
from .auth import current_user

router = APIRouter(prefix="/api", tags=["game"])


def _load_room(db: Session, code: str) -> GameSession:
    room = db.scalar(select(GameSession).where(GameSession.code == code.upper()))
    if room is None:
        raise HTTPException(status_code=404, detail="房间不存在")
    return room


@router.post("/rooms", response_model=RoomOut)
def create_room(body: CreateRoomIn,
                db: Session = Depends(get_db),
                user: User = Depends(current_user)) -> RoomOut:
    room = engine.create_room(db, user, body.rules_version)
    return RoomOut(**engine.serialize_room(db, room, user))


@router.post("/rooms/join", response_model=RoomOut)
def join_room(body: JoinRoomIn,
              db: Session = Depends(get_db),
              user: User = Depends(current_user)) -> RoomOut:
    try:
        room = engine.join_room(db, body.code.upper(), user, body.rules_version)
    except engine.RuleError as exc:
        raise HTTPException(status_code=422, detail={"code": exc.code,
                                                     "message": exc.detail}) from exc
    return RoomOut(**engine.serialize_room(db, room, user))


@router.post("/rooms/{code}/confirm", response_model=RoomOut)
def confirm_room(code: str, body: ConfirmIn,
                 db: Session = Depends(get_db),
                 user: User = Depends(current_user)) -> RoomOut:
    try:
        room = engine.confirm_room(db, code.upper(), user, body.rules_version)
    except engine.RuleError as exc:
        raise HTTPException(status_code=422, detail={"code": exc.code,
                                                     "message": exc.detail}) from exc
    return RoomOut(**engine.serialize_room(db, room, user))


@router.get("/rooms/{code}", response_model=RoomOut)
def get_room(code: str,
             db: Session = Depends(get_db),
             user: User = Depends(current_user)) -> RoomOut:
    room = _load_room(db, code)
    return RoomOut(**engine.serialize_room(db, room, user))


@router.post("/rooms/{code}/actions", response_model=GameStateOut)
def submit_action(code: str, action: ActionIn,
                  response: Response,
                  db: Session = Depends(get_db),
                  user: User = Depends(current_user)) -> GameStateOut:
    """提交一个动作。

    - 200：动作成功（或 request_id 幂等重放，见 X-Idempotent-Replay 头）
    - 409：expected_version 过期，响应体 detail.current_state 携带当前局面，
      客户端须刷新且不得替玩家改目标
    - 422：规则非法，不产生任何资源变化
    """
    try:
        room = engine.submit_action(db, code.upper(), user, action)
    except engine.VersionConflict:
        db.rollback()
        fresh = SessionLocal()
        try:
            r = fresh.scalar(select(GameSession).where(GameSession.code == code.upper()))
            state = engine.serialize_state(fresh, r, user)
        finally:
            fresh.close()
        raise HTTPException(
            status_code=409,
            detail={"code": "version_conflict",
                    "message": "局面版本已过期，请刷新后基于新局面操作",
                    "current_state": state.model_dump()},
        )
    except engine.RuleError as exc:
        db.rollback()  # 非法操作：丢弃所有暂存改动，不耗资源
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc

    replay = getattr(room, "idempotent_replay", False)
    response.headers["X-Idempotent-Replay"] = "1" if replay else "0"
    return engine.serialize_state(db, room, user)


@router.get("/rooms/{code}/state", response_model=GameStateOut)
def get_state(code: str,
              db: Session = Depends(get_db),
              user: User = Depends(current_user)) -> GameStateOut:
    room = _load_room(db, code)
    _assert_member(db, room, user)
    return engine.serialize_state(db, room, user)


@router.get("/rooms/{code}/poll", response_model=GameStateOut)
def poll_state(code: str,
               after_version: int = Query(ge=0),
               user: User = Depends(current_user)) -> GameStateOut:
    """长轮询：版本推进后返回新局面；超时则返回当前局面，客户端重新发起。"""
    deadline = time.monotonic() + config.LONG_POLL_TIMEOUT
    while True:
        db = SessionLocal()
        try:
            room = db.scalar(select(GameSession).where(GameSession.code == code.upper()))
            if room is None:
                raise HTTPException(status_code=404, detail="房间不存在")
            _assert_member(db, room, user)
            if room.version > after_version or room.status == "finished":
                return engine.serialize_state(db, room, user)
        finally:
            db.close()
        if time.monotonic() >= deadline:
            db2 = SessionLocal()
            try:
                room = db2.scalar(
                    select(GameSession).where(GameSession.code == code.upper())
                )
                return engine.serialize_state(db2, room, user)
            finally:
                db2.close()
        time.sleep(config.LONG_POLL_INTERVAL)


def _assert_member(db: Session, room: GameSession, user: User) -> None:
    if not any(p.user_id == user.id for p in room.players):
        raise HTTPException(status_code=403, detail="你不是该房间成员")
