"""用户 APP 实例注册 · 一人一 APP 一专属端口

模型关系（别混）：
    user（人）  1 ── N  app（交付物：一个老人一个 APP、一个端口）
    app         1 ── 1  pair（数据隔离单元 companion_pairs.id）
    回忆录数据全部挂 pair_id，不挂 app_id —— 换 APP、换端口，数据不动。

上传鉴权用 upload_token（不是 JWT）：APP 是长期运行的客户端，
token 泄露只需轮换一个用户，不影响其他人；JWT 过期还得让老人重新登录，不现实。
"""
import secrets
import uuid
from typing import Any, Dict, List, Optional, Union

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import (
    CompanionPair,
    MemoirApp,
    MemoirDoc,
    MemoirEvent,
    MemoirJob,
    MemoirRecording,
)

MODULE = "ai"
LLM_LANES = ("auto", "local", "cloud")
APP_STATUSES = ("active", "suspended", "archived")


def new_token() -> str:
    return "mb_" + secrets.token_urlsafe(24)


async def _pair_for_user(session: AsyncSession, user_name: str) -> int:
    """取（或建）该用户在 ai 模块下的 pair。回忆录只认这一个 pair。"""
    row = (await session.execute(
        select(CompanionPair).where(
            CompanionPair.user_name == user_name, CompanionPair.module == MODULE
        )
    )).scalar_one_or_none()
    if row:
        return row.id
    pair = CompanionPair(user_name=user_name, module=MODULE, ai_name="忆述")
    session.add(pair)
    await session.flush()
    return pair.id


def app_brief(a: MemoirApp) -> Dict[str, Any]:
    return {
        "id": a.id,
        "app_name": a.app_name,
        "user_name": a.user_name,
        "pair_id": a.pair_id,
        "port": a.port,
        "device_id": a.device_id,
        "llm_lane": a.llm_lane,
        "status": a.status,
        "app_version": a.app_version,
        "note": a.note,
        "last_seen_at": a.last_seen_at.isoformat() if a.last_seen_at else None,
        "created_at": a.created_at.isoformat() if a.created_at else None,
    }


async def create_app(
    session: AsyncSession,
    *,
    app_name: str,
    user_name: str,
    pair_id: Optional[int] = None,
    port: Optional[int] = None,
    device_id: Optional[str] = None,
    llm_lane: str = "auto",
    note: Optional[str] = None,
) -> Dict[str, Any]:
    if llm_lane not in LLM_LANES:
        raise ValueError(f"llm_lane 必须是 {LLM_LANES} 之一")
    if port is not None:
        dup = (await session.execute(
            select(MemoirApp).where(MemoirApp.port == port, MemoirApp.status != "archived")
        )).scalar_one_or_none()
        if dup:
            raise ValueError(f"端口 {port} 已被 {dup.app_name} 占用")

    pid = pair_id or await _pair_for_user(session, user_name)
    app = MemoirApp(
        id=uuid.uuid4().hex,
        app_name=app_name,
        user_name=user_name,
        pair_id=pid,
        upload_token=new_token(),
        port=port,
        device_id=device_id,
        llm_lane=llm_lane,
        note=note,
    )
    session.add(app)
    await session.commit()
    return {**app_brief(app), "upload_token": app.upload_token}


async def list_apps(session: AsyncSession, *, status: Optional[str] = None) -> List[Dict[str, Any]]:
    q = select(MemoirApp)
    if status:
        q = q.where(MemoirApp.status == status)
    q = q.order_by(MemoirApp.created_at)
    apps = (await session.execute(q)).scalars().all()
    return [app_brief(a) for a in apps]


async def resolve_by_token(session: AsyncSession, token: str) -> Optional[MemoirApp]:
    """上传入口鉴权：token → app。只认 active，顺带更新 last_seen。"""
    if not token:
        return None
    app = (await session.execute(
        select(MemoirApp).where(MemoirApp.upload_token == token)
    )).scalar_one_or_none()
    if not app or app.status != "active":
        return None
    return app


async def touch(session: AsyncSession, app: Union[MemoirApp, str]) -> None:
    """更新 last_seen_at。

    🔴 2026-12-06 修：`chunked_upload.apps_svc_touch` 传的是 **app_id 字符串**，
    这里却当成 ORM 对象直接 `app.last_seen_at = ...` → AttributeError（'str' object has no
    attribute 'last_seen_at'）→ 每次「最后一片」都回 500（APP 重试一次才过）。
    现在两种入参都收：给字符串就自己查一遍，查不到就静默跳过（记账失败不该让上传失败）。
    """
    from datetime import datetime
    if isinstance(app, str):
        app = (await session.execute(
            select(MemoirApp).where(MemoirApp.id == app)
        )).scalar_one_or_none()
        if app is None:
            return
    app.last_seen_at = datetime.utcnow()
    await session.commit()


async def rotate_token(session: AsyncSession, app_id: str) -> Dict[str, Any]:
    app = (await session.execute(
        select(MemoirApp).where(MemoirApp.id == app_id)
    )).scalar_one_or_none()
    if not app:
        raise ValueError("app 不存在")
    app.upload_token = new_token()
    await session.commit()
    return {"id": app.id, "upload_token": app.upload_token}


async def set_status(session: AsyncSession, app_id: str, status: str) -> Dict[str, Any]:
    if status not in APP_STATUSES:
        raise ValueError(f"status 必须是 {APP_STATUSES} 之一")
    app = (await session.execute(
        select(MemoirApp).where(MemoirApp.id == app_id)
    )).scalar_one_or_none()
    if not app:
        raise ValueError("app 不存在")
    app.status = status
    await session.commit()
    return app_brief(app)


async def set_lane(session: AsyncSession, app_id: str, lane: str) -> Dict[str, Any]:
    if lane not in LLM_LANES:
        raise ValueError(f"llm_lane 必须是 {LLM_LANES} 之一")
    app = (await session.execute(
        select(MemoirApp).where(MemoirApp.id == app_id)
    )).scalar_one_or_none()
    if not app:
        raise ValueError("app 不存在")
    app.llm_lane = lane
    await session.commit()
    return app_brief(app)


async def app_usage(session: AsyncSession, pair_id: int) -> Dict[str, Any]:
    """单个用户的用量概览（后台首页表格用）。"""

    async def _count(model, *where):
        return int((await session.execute(
            select(func.count()).select_from(model).where(*where)
        )).scalar() or 0)

    return {
        "recordings": await _count(MemoirRecording, MemoirRecording.pair_id == pair_id),
        "recordings_pending": await _count(
            MemoirRecording, MemoirRecording.pair_id == pair_id,
            MemoirRecording.status == "transcribed"),
        "events": await _count(MemoirEvent, MemoirEvent.pair_id == pair_id),
        "events_confirmed": await _count(
            MemoirEvent, MemoirEvent.pair_id == pair_id, MemoirEvent.status == "confirmed"),
        "events_pending": await _count(
            MemoirEvent, MemoirEvent.pair_id == pair_id, MemoirEvent.status == "pending"),
        "events_conflict": await _count(
            MemoirEvent, MemoirEvent.pair_id == pair_id, MemoirEvent.status == "conflict"),
        "docs": await _count(MemoirDoc, MemoirDoc.pair_id == pair_id),
        "jobs_queued": await _count(
            MemoirJob, MemoirJob.pair_id == pair_id, MemoirJob.status == "queued"),
    }
