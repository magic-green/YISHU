"""管理端令牌校验（忆述独立版最小实现）。

原项目后台管理路由已裁掉，仅保留回忆录管理端依赖的 JWT 签发/校验函数。
"""
from datetime import datetime, timedelta

from fastapi import HTTPException
from jose import JWTError, jwt

from core.config import settings

ALGORITHM = "HS256"
TOKEN_EXPIRE_HOURS = 24


def create_admin_token(username: str) -> str:
    expire = datetime.utcnow() + timedelta(hours=TOKEN_EXPIRE_HOURS)
    to_encode = {"sub": username, "exp": expire, "type": "admin"}
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=ALGORITHM)


def verify_admin_token(token: str) -> str:
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type") != "admin":
            raise HTTPException(status_code=401, detail="无效的管理员令牌")
        username = payload.get("sub")
        if username is None:
            raise HTTPException(status_code=401, detail="无效的管理员令牌")
        return username
    except JWTError:
        raise HTTPException(status_code=401, detail="管理员令牌已过期或无效")
