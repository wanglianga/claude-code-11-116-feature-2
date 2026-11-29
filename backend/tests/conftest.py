"""pytest 公共夹具：独立测试库、HTTP 客户端、对局搭建与确定性改牌辅助。"""
import os

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://ccdev:ccdev@127.0.0.1:5432/ccdev_test",
)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.cards import get_card  # noqa: E402
from app.database import SessionLocal, engine as db_engine  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402
from app.models import Base, CardInstance, GamePlayer, GameSession, User  # noqa: E402

RULES = "1.0.0"


@pytest.fixture(scope="session", autouse=True)
def _reset_schema():
    """测试库可能残留旧版表结构；会话开始时整体重建，保证新列/新表存在。"""
    Base.metadata.drop_all(bind=db_engine)
    Base.metadata.create_all(bind=db_engine)
    yield
    Base.metadata.drop_all(bind=db_engine)
    Base.metadata.create_all(bind=db_engine)


@pytest.fixture(autouse=True)
def _clean_tables_between_tests():
    """每个用例前清空业务表并重建演示账号，杜绝占用/草稿等跨用例污染。"""
    from app.security import hash_password

    with db_engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
    session = SessionLocal()
    try:
        for username, password in (("alice", "demo1234"), ("bob", "demo1234")):
            session.add(User(username=username, password_hash=hash_password(password)))
        session.commit()
    finally:
        session.close()
    yield


@pytest.fixture(scope="session")
def app():
    return fastapi_app


@pytest.fixture(scope="session")
def client(app):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def _login(client, username: str, password: str = "demo1234") -> dict:
    resp = client.post("/api/auth/login", json={"username": username,
                                                 "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def alice(client):
    return _login(client, "alice")


@pytest.fixture
def bob(client):
    return _login(client, "bob")


@pytest.fixture
def started_game(client, alice, bob):
    """建房 -> 加入 -> 双方确认同规则版，返回 (code, alice_state, bob_state)。"""
    code = client.post("/api/rooms", json={"rules_version": RULES},
                       headers=alice).json()["code"]
    client.post("/api/rooms/join", json={"code": code, "rules_version": RULES},
                headers=bob)
    client.post(f"/api/rooms/{code}/confirm", json={"rules_version": RULES},
                headers=alice)
    r = client.post(f"/api/rooms/{code}/confirm", json={"rules_version": RULES},
                    headers=bob)
    assert r.status_code == 200
    sa = client.get(f"/api/rooms/{code}/state", headers=alice).json()
    sb = client.get(f"/api/rooms/{code}/state", headers=bob).json()
    assert sa["status"] == "active"
    return code, sa, sb


# ---------------------------------------------------------------- 确定性改牌

def get_room(db, code: str) -> GameSession:
    return db.scalar(select(GameSession).where(GameSession.code == code))


def get_player(db, room: GameSession, slot: int) -> GamePlayer:
    return db.scalar(
        select(GamePlayer).where(
            GamePlayer.session_id == room.id, GamePlayer.slot == slot
        )
    )


def _purge_zone(db, room_id: int, slot: int, zone: str) -> None:
    rows = db.scalars(
        select(CardInstance).where(
            CardInstance.session_id == room_id,
            CardInstance.owner_slot == slot,
            CardInstance.zone == zone,
        )
    ).all()
    for row in rows:
        db.delete(row)


def set_hand(db, room: GameSession, slot: int, card_ids: list[str]) -> None:
    """把指定玩家手牌替换为确定的卡牌（测试用）。"""
    _purge_zone(db, room.id, slot, "hand")
    for idx, cid in enumerate(card_ids):
        db.add(CardInstance(uid=f"hand-{slot}-{cid}-{idx}-{room.id}",
                            session_id=room.id, owner_slot=slot,
                            card_id=cid, zone="hand", zone_index=idx))
    p = get_player(db, room, slot)
    p.hand_size = len(card_ids)
    db.commit()


def empty_deck(db, room: GameSession, slot: int) -> None:
    _purge_zone(db, room.id, slot, "deck")
    get_player(db, room, slot).deck_size = 0
    db.commit()


def set_energy(db, room: GameSession, slot: int, energy: int) -> None:
    get_player(db, room, slot).energy = energy
    db.commit()


def set_health(db, room: GameSession, slot: int, health: int) -> None:
    get_player(db, room, slot).health = health
    db.commit()


def put_board_unit(db, room: GameSession, slot: int, card_id: str,
                   *, can_attack: bool = True, uid: str | None = None) -> CardInstance:
    """在场上放置一个满状态单位（测试用）。"""
    definition = get_card(card_id)
    existing = db.scalars(
        select(CardInstance).where(
            CardInstance.session_id == room.id,
            CardInstance.owner_slot == slot,
            CardInstance.zone == "board",
        )
    ).all()
    unit = CardInstance(
        uid=uid or f"board-{slot}-{card_id}-{len(existing)}-{room.id}",
        session_id=room.id, owner_slot=slot, card_id=card_id, zone="board",
        zone_index=len(existing), attack=definition.attack,
        current_health=definition.health, max_health=definition.health,
        guard=definition.guard, can_attack=can_attack, attacks_used=0,
    )
    db.add(unit)
    db.commit()
    db.refresh(unit)
    return unit


def play(client, headers, code: str, request_id: str, expected_version: int, **kw):
    body = {"request_id": request_id, "expected_version": expected_version,
            "action_type": kw.pop("action_type"), **kw}
    return client.post(f"/api/rooms/{code}/actions", json=body, headers=headers)
