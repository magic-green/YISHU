"""回忆录账号层：注册 / 登录 / 凭证绑定

设计原则：
1. 账号只回答「你是谁」，数据隔离仍然靠 pair_id；
2. 密码永远只存 salt + PBKDF2 哈希，明文不落库、不进日志；
3. 一个账号对应一个 memoir_apps 实例（upload_token），
   APP 登录后拿这个 token，之后所有请求按 token 归属，前端传的 pair_id 不作数。
"""
import hashlib
import hmac
import re
import secrets
import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import MemoirAccount, MemoirApp

from . import apps as apps_svc

USERNAME_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_.\-\u4e00-\u9fff]{1,31}$")
PBKDF2_ROUNDS = 200_000


def _derive(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("ascii"), PBKDF2_ROUNDS
    ).hex()


def _new_salt() -> str:
    return secrets.token_hex(16)


def _check_args(username: str, password: str) -> None:
    u = (username or "").strip()
    if not USERNAME_RE.match(u):
        raise ValueError("用户名需 2–32 位，中英文/数字/下划线均可，不能以标点开头")
    if not password or len(password) < 8:
        raise ValueError("密码至少 8 位")


def _brief(a: MemoirAccount, app: Optional[MemoirApp]) -> Dict[str, Any]:
    return {
        "username": a.username,
        "display_name": a.display_name or a.username,
        "pair_id": a.pair_id,
        "token": app.upload_token if app else None,
        "status": a.status,
    }


async def register(session: AsyncSession, username: str, password: str,
                   *, display_name: Optional[str] = None) -> Dict[str, Any]:
    """注册新账号：建 pair + 建 APP 凭证 + 建账号，一步到位。"""
    u = (username or "").strip()
    _check_args(u, password)
    # 🔴 账号不区分大小写：手机输入法/自动填充会改变账号名大小写，
    # 统一按小写存与查，避免「明明注册过却说账号不存在」。
    u_key = u.lower()

    exists = (await session.execute(
        select(MemoirAccount).where(func.lower(MemoirAccount.username) == u_key)
    )).scalar_one_or_none()
    if exists:
        raise ValueError("用户名已存在，请直接登录")

    pair_id = await apps_svc._pair_for_user(session, u)
    token = apps_svc.new_token()
    app = MemoirApp(
        id=uuid.uuid4().hex,
        app_name=f"{(display_name or u)}的回忆录",
        user_name=u,
        pair_id=pair_id,
        upload_token=token,
        status="active",
        llm_lane="auto",
        note="账号注册时自动创建",
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    session.add(app)
    await session.flush()

    salt = _new_salt()
    acc = MemoirAccount(
        id=uuid.uuid4().hex,
        username=u_key,
        display_name=(display_name or u).strip()[:100] or None,
        password_salt=salt,
        password_hash=_derive(password, salt),
        pair_id=pair_id,
        app_id=app.id,
        status="active",
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    session.add(acc)
    await session.commit()
    return _brief(acc, app)


async def login(session: AsyncSession, username: str, password: str) -> Dict[str, Any]:
    """登录：验证密码，返回该账号的上传凭证。用户名不区分大小写。"""
    u = (username or "").strip().lower()
    acc = (await session.execute(
        select(MemoirAccount).where(func.lower(MemoirAccount.username) == u)
    )).scalar_one_or_none()
    if not acc:
        raise ValueError("账号不存在，请先注册")
    if acc.status != "active":
        raise ValueError("账号已停用，请联系管理员")
    got = _derive(password or "", acc.password_salt)
    if not hmac.compare_digest(got, acc.password_hash):
        raise ValueError("密码不对")

    app = None
    if acc.app_id:
        app = (await session.execute(
            select(MemoirApp).where(MemoirApp.id == acc.app_id)
        )).scalar_one_or_none()
    if app and app.status != "active":
        raise ValueError("该账号的 APP 凭证已停用，请联系管理员")
    return _brief(acc, app)


async def bind_existing(session: AsyncSession, username: str, password: str,
                        *, pair_id: int, token: str,
                        display_name: Optional[str] = None) -> Dict[str, Any]:
    """把已有 pair/token（历史数据）挂到一个新账号上。用于迁移，不开放给前端。"""
    u = (username or "").strip()
    _check_args(u, password)
    u_key = u.lower()
    if (await session.execute(
        select(MemoirAccount).where(func.lower(MemoirAccount.username) == u_key)
    )).scalar_one_or_none():
        raise ValueError("用户名已存在")

    app = (await session.execute(
        select(MemoirApp).where(MemoirApp.upload_token == token)
    )).scalar_one_or_none()
    if not app:
        raise ValueError("找不到该凭证对应的 APP 实例")

    salt = _new_salt()
    acc = MemoirAccount(
        id=uuid.uuid4().hex,
        username=u_key,
        display_name=(display_name or u).strip()[:100] or None,
        password_salt=salt,
        password_hash=_derive(password, salt),
        pair_id=pair_id,
        app_id=app.id,
        status="active",
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    session.add(acc)
    await session.commit()
    return _brief(acc, app)
