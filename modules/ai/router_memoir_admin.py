"""回忆录 · 后台管理 API（/api/memoir/admin）

给 owner 用的运营后台后端：
    APP/用户管理   → 一人一 APP 一端口，token 轮换、通道策略、停用
    任务队列       → 谁在跑什么、失败原因、重跑
    复核队列       → 跨用户待核对事件（老人回忆录必须人来确认）
    通道状态       → 本地/云端各自成功率、耗时、冷却
    总览           → 每个用户的素材量与进度

鉴权复用现有后台管理员 JWT（modules/admin/router.py::verify_admin_token），
**延迟 import** 以避免模块级循环依赖。
"""
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import get_session
from core.models.db_models import (
    MemoirApp,
    MemoirDoc,
    MemoirEvent,
    MemoirEventPerson,
    MemoirJob,
    MemoirLlmCall,
    MemoirPerson,
    MemoirRecording,
)

from .memoir import apps as apps_svc
from .memoir import jobs as jobs_svc
from .memoir import lane as lane_svc
from .memoir import worker as worker_svc

router = APIRouter(prefix="/api/memoir/admin", tags=["AI Memoir Admin"])


async def require_admin(request: Request) -> str:
    """后台令牌校验（复用 admin 模块的 JWT 实现）。"""
    from modules.admin.router import verify_admin_token

    token = ""
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        token = auth[7:]
    token = token or request.headers.get("X-Admin-Token", "") or request.query_params.get("token", "")
    if not token:
        raise HTTPException(status_code=401, detail="缺少后台令牌")
    return verify_admin_token(token)


# ── 请求体 ───────────────────────────────────────────────────────────────

class AppIn(BaseModel):
    app_name: str
    user_name: str
    pair_id: Optional[int] = None
    port: Optional[int] = None
    device_id: Optional[str] = None
    llm_lane: str = "auto"
    note: Optional[str] = None


class AppPatch(BaseModel):
    app_name: Optional[str] = None
    port: Optional[int] = None
    device_id: Optional[str] = None
    llm_lane: Optional[str] = None
    status: Optional[str] = None
    note: Optional[str] = None


class JobIn(BaseModel):
    pair_id: int
    job_type: str
    payload: Dict[str, Any] = {}
    app_id: Optional[str] = None
    priority: int = 5


class BulkStatusIn(BaseModel):
    event_ids: List[str]
    status: str


# ── 总览 ─────────────────────────────────────────────────────────────────

@router.get("/overview")
async def overview(_: str = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    app_rows = (await session.execute(select(MemoirApp))).scalars().all()
    items = []
    for a in app_rows:
        usage = await apps_svc.app_usage(session, a.pair_id)
        items.append({**apps_svc.app_brief(a), "usage": usage})

    job_counts = {}
    for st in ("queued", "running", "done", "failed", "canceled"):
        job_counts[st] = int((await session.execute(
            select(func.count()).select_from(MemoirJob).where(MemoirJob.status == st)
        )).scalar() or 0)

    return {
        "apps": items,
        "app_count": len(items),
        "active_apps": sum(1 for a in items if a["status"] == "active"),
        "jobs": job_counts,
        "worker": worker_svc.status(),
        "llm": {
            "enabled": lane_svc.LLM_ENABLED,
            "global_policy": lane_svc.GLOBAL_POLICY or "auto",
            "task_policy": lane_svc.TASK_POLICY,
        },
    }


# ── APP / 用户 ───────────────────────────────────────────────────────────

@router.post("/apps")
async def create_app(body: AppIn, _: str = Depends(require_admin),
                     session: AsyncSession = Depends(get_session)):
    try:
        return await apps_svc.create_app(
            session,
            app_name=body.app_name, user_name=body.user_name, pair_id=body.pair_id,
            port=body.port, device_id=body.device_id, llm_lane=body.llm_lane, note=body.note,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/apps")
async def get_apps(status: Optional[str] = None, _: str = Depends(require_admin),
                   session: AsyncSession = Depends(get_session)):
    return {"items": await apps_svc.list_apps(session, status=status)}


@router.get("/apps/{app_id}")
async def get_app(app_id: str, _: str = Depends(require_admin),
                  session: AsyncSession = Depends(get_session)):
    a = (await session.execute(select(MemoirApp).where(MemoirApp.id == app_id))).scalar_one_or_none()
    if not a:
        raise HTTPException(status_code=404, detail="app 不存在")
    return {**apps_svc.app_brief(a), "usage": await apps_svc.app_usage(session, a.pair_id)}


@router.patch("/apps/{app_id}")
async def patch_app(app_id: str, body: AppPatch, _: str = Depends(require_admin),
                    session: AsyncSession = Depends(get_session)):
    a = (await session.execute(select(MemoirApp).where(MemoirApp.id == app_id))).scalar_one_or_none()
    if not a:
        raise HTTPException(status_code=404, detail="app 不存在")
    try:
        if body.status:
            await apps_svc.set_status(session, app_id, body.status)
        if body.llm_lane:
            await apps_svc.set_lane(session, app_id, body.llm_lane)
        for f in ("app_name", "port", "device_id", "note"):
            v = getattr(body, f)
            if v is not None:
                setattr(a, f, v)
        await session.commit()
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    await session.refresh(a)
    return apps_svc.app_brief(a)


@router.post("/apps/{app_id}/rotate-token")
async def rotate_token(app_id: str, _: str = Depends(require_admin),
                       session: AsyncSession = Depends(get_session)):
    try:
        return await apps_svc.rotate_token(session, app_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/apps/{app_id}/usage")
async def app_usage(app_id: str, _: str = Depends(require_admin),
                    session: AsyncSession = Depends(get_session)):
    a = (await session.execute(select(MemoirApp).where(MemoirApp.id == app_id))).scalar_one_or_none()
    if not a:
        raise HTTPException(status_code=404, detail="app 不存在")
    return await apps_svc.app_usage(session, a.pair_id)


# ── 任务队列 ─────────────────────────────────────────────────────────────

@router.post("/jobs")
async def create_job(body: JobIn, _: str = Depends(require_admin),
                     session: AsyncSession = Depends(get_session)):
    try:
        return await jobs_svc.enqueue(
            session, body.pair_id, body.job_type, body.payload,
            app_id=body.app_id, priority=body.priority,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/jobs")
async def get_jobs(pair_id: Optional[int] = None, status: Optional[str] = None,
                   limit: int = 50, _: str = Depends(require_admin),
                   session: AsyncSession = Depends(get_session)):
    return {"items": await jobs_svc.list_jobs(session, pair_id=pair_id, status=status,
                                              limit=min(limit, 200))}


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str, _: str = Depends(require_admin),
                     session: AsyncSession = Depends(get_session)):
    try:
        return await jobs_svc.cancel(session, job_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.post("/jobs/{job_id}/retry")
async def retry_job(job_id: str, _: str = Depends(require_admin),
                    session: AsyncSession = Depends(get_session)):
    try:
        return await jobs_svc.retry(session, job_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


# ── 复核队列（跨用户）────────────────────────────────────────────────────

@router.get("/review-queue")
async def review_queue(pair_id: Optional[int] = None, limit: int = 100,
                       _: str = Depends(require_admin),
                       session: AsyncSession = Depends(get_session)):
    """所有待核对事件。老人回忆录不能靠模型自动确认，必须人来点。"""
    q = select(MemoirEvent).where(MemoirEvent.status == "pending")
    if pair_id:
        q = q.where(MemoirEvent.pair_id == pair_id)
    q = q.order_by(MemoirEvent.pair_id, func.coalesce(MemoirEvent.year_start, 9999)).limit(min(limit, 300))
    events = (await session.execute(q)).scalars().all()

    pids = [e.id for e in events]
    rows = (await session.execute(
        select(MemoirEventPerson.event_id, MemoirPerson.name)
        .join(MemoirPerson, MemoirPerson.id == MemoirEventPerson.person_id)
        .where(MemoirEventPerson.event_id.in_(pids))
    )).all() if pids else []
    pmap: Dict[str, List[str]] = {}
    for eid, name in rows:
        pmap.setdefault(eid, []).append(name)

    return {
        "count": len(events),
        "items": [
            {
                "id": e.id, "pair_id": e.pair_id, "time_label": e.time_label,
                "year_start": e.year_start, "summary": e.summary,
                "original_quote": e.original_quote, "people": pmap.get(e.id, []),
                "status": e.status,
            }
            for e in events
        ],
    }


@router.post("/review-queue/bulk-status")
async def bulk_status(body: BulkStatusIn, _: str = Depends(require_admin),
                      session: AsyncSession = Depends(get_session)):
    allowed = ("pending", "confirmed", "conflict", "archived")
    if body.status not in allowed:
        raise HTTPException(status_code=422, detail=f"status 必须是 {allowed}")
    if len(body.event_ids) > 500:
        raise HTTPException(status_code=422, detail="单次最多 500 条")
    events = (await session.execute(
        select(MemoirEvent).where(MemoirEvent.id.in_(body.event_ids))
    )).scalars().all()
    for e in events:
        e.status = body.status
    await session.commit()
    return {"updated": len(events), "status": body.status}


# ── LLM 通道 ─────────────────────────────────────────────────────────────

@router.get("/llm/status")
async def llm_status(_: str = Depends(require_admin)):
    return await lane_svc.status()


@router.get("/llm/stats")
async def llm_stats(hours: int = 24, _: str = Depends(require_admin),
                    session: AsyncSession = Depends(get_session)):
    since = datetime.utcnow() - timedelta(hours=max(1, min(hours, 720)))
    rows = (await session.execute(
        select(
            MemoirLlmCall.lane, MemoirLlmCall.task, MemoirLlmCall.ok,
            func.count(), func.avg(MemoirLlmCall.latency_ms),
            func.sum(MemoirLlmCall.prompt_chars), func.sum(MemoirLlmCall.reply_chars),
        )
        .where(MemoirLlmCall.created_at >= since)
        .group_by(MemoirLlmCall.lane, MemoirLlmCall.task, MemoirLlmCall.ok)
    )).all()

    out: Dict[str, Any] = {}
    for lane, task, ok, cnt, avg_ms, pchars, rchars in rows:
        key = f"{lane}:{task}"
        d = out.setdefault(key, {"lane": lane, "task": task, "ok": 0, "fail": 0,
                                 "avg_latency_ms": 0, "prompt_chars": 0, "reply_chars": 0})
        if ok:
            d["ok"] += int(cnt)
            d["avg_latency_ms"] = int(avg_ms or 0)
            d["prompt_chars"] += int(pchars or 0)
            d["reply_chars"] += int(rchars or 0)
        else:
            d["fail"] += int(cnt)
    return {"hours": hours, "items": list(out.values())}


@router.get("/worker")
async def worker_status(_: str = Depends(require_admin)):
    return worker_svc.status()
