"""FastAPI 应用入口。"""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select

from . import config
from .database import engine as db_engine
from .models import Base, User
from .routers import auth as auth_router
from .routers import builder as builder_router
from .routers import game as game_router
from .security import hash_password


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 建表（演示规模用 create_all；生产可换 Alembic）
    Base.metadata.create_all(bind=db_engine)
    # 内置虚构演示账号
    from .database import SessionLocal

    db = SessionLocal()
    try:
        for username, password in config.DEMO_USERS:
            exists = db.scalar(select(User.id).where(User.username == username))
            if not exists:
                db.add(User(username=username, password_hash=hash_password(password)))
        db.commit()
    finally:
        db.close()
    yield


app = FastAPI(
    title="在线卡牌对战服务",
    version=config.RULES_VERSION,
    description="双人回合制卡牌对战：版本号乐观检测 + 请求号幂等 + 行锁串行的并发协议",
    lifespan=lifespan,
)

# 本地开发允许前端 dev server 跨域；compose 中由同源 nginx 反代
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router.router)
app.include_router(builder_router.router)
app.include_router(game_router.router)


@app.get("/api/health", tags=["meta"])
def health() -> dict:
    return {"status": "ok", "rules_version": config.RULES_VERSION}
