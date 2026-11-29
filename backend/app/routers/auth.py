"""账号路由：本地虚构账号的注册/登录，进程内令牌。"""
from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User
from ..schemas import AuthIn, TokenOut
from ..security import hash_password, issue_token, resolve_token, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


def current_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> User:
    """Bearer 令牌解析依赖。"""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="缺少登录令牌")
    token = authorization.removeprefix("Bearer ").strip()
    user_id = resolve_token(token)
    if user_id is None:
        raise HTTPException(status_code=401, detail="令牌无效或已过期")
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="用户不存在")
    return user


@router.post("/register", response_model=TokenOut)
def register(body: AuthIn, db: Session = Depends(get_db)) -> TokenOut:
    exists = db.scalar(select(User.id).where(User.username == body.username))
    if exists:
        raise HTTPException(status_code=409, detail="用户名已存在")
    user = User(username=body.username, password_hash=hash_password(body.password))
    db.add(user)
    db.commit()
    db.refresh(user)
    return TokenOut(token=issue_token(user.id), user_id=user.id, username=user.username)


@router.post("/login", response_model=TokenOut)
def login(body: AuthIn, db: Session = Depends(get_db)) -> TokenOut:
    user = db.scalar(select(User).where(User.username == body.username))
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    return TokenOut(token=issue_token(user.id), user_id=user.id, username=user.username)


@router.get("/me")
def me(user: User = Depends(current_user)) -> dict:
    """供前端刷新/重连时校验本地令牌是否仍然有效。"""
    return {"user_id": user.id, "username": user.username}
