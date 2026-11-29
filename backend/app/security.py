"""密码哈希与简易登录令牌（本地虚构账号，不接外部身份服务）。"""
import hashlib
import hmac
import secrets

from . import config


def hash_password(password: str) -> str:
    # 单用户演示服务，采用 sha256 + 随机 salt；不用于生产强度场景
    salt = secrets.token_hex(16)
    digest = hashlib.sha256((salt + password).encode()).hexdigest()
    return f"{salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, digest = stored.split("$", 1)
    except ValueError:
        return False
    candidate = hashlib.sha256((salt + password).encode()).hexdigest()
    return hmac.compare_digest(candidate, digest)


def make_token() -> str:
    return secrets.token_urlsafe(32)


# 令牌 -> 用户 id 的进程内映射；单实例部署足够，重启后需重新登录
_TOKENS: dict[str, int] = {}


def issue_token(user_id: int) -> str:
    token = make_token()
    _TOKENS[token] = user_id
    return token


def resolve_token(token: str | None) -> int | None:
    if not token:
        return None
    return _TOKENS.get(token)


def revoke_token(token: str) -> None:
    _TOKENS.pop(token, None)
