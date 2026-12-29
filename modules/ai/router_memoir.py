"""回忆录个人历史数据库 · API 路由

挂在 /api/ai/memoir 下。与 modules/ai/router.py 的既有接口共存：
    /api/ai/chat /memories /asr /tts /status      —— 原样不动
    /api/ai/memoir/generate                        —— 原样不动（前端 ai.html 在调）

本文件只做 HTTP 薄壳，业务全在 modules/ai/memoir/*.py。
所有查询强制带 pair_id（多用户隔离，现有 3 个 ai pair）。
"""
import logging
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import get_session
from core.models.db_models import (
    MemoirDoc,
    MemoirEvent,
    MemoirEventPerson,
    MemoirEventRecording,
    MemoirPerson,
    MemoirPlace,
    MemoirRecording,
)

from .memoir import account as account_svc, compose, export, graph, ingest, interviewer as interviewer_svc, merge, print_book, search, style as style_svc, terms, timeline
from .memoir.transcript_clean import clean_text as _clean_asr
from .memoir.timeutil import local_dt

router = APIRouter(prefix="/api/ai/memoir", tags=["AI Memoir"])

logger = logging.getLogger(__name__)


def _require_pair(pair_id: int) -> int:
    if pair_id is None or int(pair_id) <= 0:
        raise HTTPException(status_code=422, detail="pair_id 必填且必须为正整数")
    return int(pair_id)


def _owner_pair() -> int:
    """不带凭证的网页工作台只能访问 owner 的 pair（与 core/main.py 中间件一致）。"""
    import os
    try:
        return int(os.getenv("MEMOIR_OWNER_PAIR", "1"))
    except ValueError:
        return 1


async def _check_pair_access(request: Request, session: AsyncSession, pair_id: int) -> None:
    """按 id 取对象的接口（没有 pair_id 入参）补一道归属校验。

    带有效凭证 → 对象必须属于凭证的 pair，否则当不存在（404）；
    不带凭证 → 只放行 owner 的 pair，别的 pair 401。
    """
    token = request.headers.get("x-memoir-token")
    if token:
        app = await _app_from_token(session, token)
        if int(pair_id or 0) != app.pair_id:
            raise HTTPException(status_code=404, detail="不存在")
    elif int(pair_id or 0) != _owner_pair():
        raise HTTPException(status_code=401, detail="需要登录凭证：请用 APP 登录后的账号访问")


# ── 账号（注册 / 登录）───────────────────────────────────────────────────
class AccountIn(BaseModel):
    username: str
    password: str
    display_name: Optional[str] = None


class AppLogIn(BaseModel):
    text: str
    kind: str = "log"


# 公网可访问的登录/注册接口必须限流，否则 4 位密码会被在线爆破
_auth_attempts: dict = {}


def _auth_allow(key: str, *, limit: int = 8, window: int = 300) -> bool:
    now = time.time()
    old = _auth_attempts.get(key)
    if not old or now - old[0] > window:
        _auth_attempts[key] = [now, 1]
        return True
    old[1] += 1
    return old[1] <= limit


@router.post("/account/register")
async def account_register(body: AccountIn, session: AsyncSession = Depends(get_session)):
    """注册：建账号 + 专属 pair + 上传凭证。成功后 APP 直接拿 token 用。

    默认关闭（2026-12-14）：账号由 owner 建，公网开放的注册口会被刷。
    确需开放时设环境变量 MEMOIR_OPEN_REGISTER=1。
    """
    import os
    if os.getenv("MEMOIR_OPEN_REGISTER", "0") != "1":
        raise HTTPException(status_code=403, detail="注册已关闭，请联系管理员开通账号")
    try:
        return await account_svc.register(
            session, body.username, body.password, display_name=body.display_name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/account/login")
async def account_login(body: AccountIn, request: Request,
                        session: AsyncSession = Depends(get_session)):
    """登录：验证用户名密码，返回该账号的上传凭证。"""
    # 经 Cloudflare 隧道时 request.client.host 恒为 127.0.0.1，限流必须看真实 IP
    ip = (request.headers.get("cf-connecting-ip")
          or (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
          or (request.client.host if request.client else "?"))
    key = f"login:{ip}:{(body.username or '').strip().lower()}"
    if not _auth_allow(key):
        raise HTTPException(status_code=429, detail="尝试次数过多，请 5 分钟后再试")
    try:
        return await account_svc.login(session, body.username, body.password)
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))


@router.get("/account/me")
async def account_me(
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """APP 用本地 token 自检：凭证属于哪个账号、哪个 pair。"""
    from core.models.db_models import MemoirAccount
    from .memoir import apps as apps_svc
    app = await apps_svc.resolve_by_token(session, x_memoir_token or "")
    if not app:
        raise HTTPException(status_code=401, detail="凭证无效或已停用，请重新登录")
    # 账号名取自 memoir_accounts（登录用的名字），不是 pair.user_name（可能是真实姓名这种显示名）
    acc = (await session.execute(
        select(MemoirAccount).where(MemoirAccount.app_id == app.id)
    )).scalar_one_or_none()
    return {"username": acc.username if acc else app.user_name,
            "display_name": (acc.display_name if acc else None) or app.user_name,
            "pair_id": app.pair_id, "app_name": app.app_name, "status": app.status}


# ── 请求体 ───────────────────────────────────────────────────────────────

class RecordingIn(BaseModel):
    pair_id: int = 1
    audio_path: Optional[str] = None
    transcript_path: Optional[str] = None
    duration: int = 0
    recorded_at: Optional[str] = None
    source_type: str = "manual"
    note: Optional[str] = None


class ExtractIn(BaseModel):
    pair_id: int = 1
    recording_ids: Optional[List[str]] = None
    force: bool = False
    dry_run: bool = False


class EventPatch(BaseModel):
    time_label: Optional[str] = None
    year_start: Optional[int] = None
    year_end: Optional[int] = None
    month_start: Optional[int] = None
    time_precision: Optional[str] = None
    place_id: Optional[str] = None
    # 2026-11-28 owner 要求「地点也能改」：手机端只填地名，后端按名找/建 place 再落 place_id。
    place_name: Optional[str] = None
    # 同理「人物也能改」：传人名/叫法数组，后端做别名命中与群体展开后重建关联。
    people: Optional[List[str]] = None
    summary: Optional[str] = None
    content: Optional[str] = None
    original_quote: Optional[str] = None
    emotion: Optional[str] = None
    chapter: Optional[str] = None


class StatusIn(BaseModel):
    status: str


class ChapterIn(BaseModel):
    pair_id: int = 1
    chapter: Optional[str] = None
    event_ids: Optional[List[str]] = None
    title: Optional[str] = None
    style: str = "personal"
    word_count: Optional[int] = None      # 留空 = 按素材量自动定（细节保全模式）
    use_style: bool = True   # 有文笔画像就自动套用；False = 做 A/B 对照
    detail_level: str = "full"            # full=细节保全（默认）/ normal=旧口径


class MergeIn(BaseModel):
    keep_id: str
    drop_id: str


# ── 录音 ─────────────────────────────────────────────────────────────────

@router.post("/recordings")
async def create_recording(body: RecordingIn, session: AsyncSession = Depends(get_session)):
    pair_id = _require_pair(body.pair_id)
    recorded_at = None
    if body.recorded_at:
        try:
            recorded_at = local_dt(body.recorded_at)
        except Exception:
            recorded_at = None

    chars = 0
    if body.transcript_path:
        try:
            _, text = ingest.read_transcript(body.transcript_path)
            chars = len(text)
        except Exception:
            chars = 0

    rec = MemoirRecording(
        id=uuid.uuid4().hex,
        pair_id=pair_id,
        audio_path=body.audio_path,
        transcript_path=body.transcript_path,
        transcript_chars=chars,
        duration=body.duration or 0,
        recorded_at=recorded_at,
        source_type=body.source_type or "manual",
        status="transcribed",
        note=body.note,
    )
    session.add(rec)
    await session.commit()
    return {"id": rec.id, "pair_id": pair_id, "transcript_chars": chars, "status": rec.status}


@router.get("/recordings")
async def list_recordings(
    pair_id: int = Query(1),
    status: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
):
    pair_id = _require_pair(pair_id)
    q = select(MemoirRecording).where(MemoirRecording.pair_id == pair_id)
    if status:
        q = q.where(MemoirRecording.status == status)
    q = q.order_by(MemoirRecording.recorded_at.desc()).limit(limit).offset(offset)
    rows = (await session.execute(q)).scalars().all()
    return [
        {
            "id": r.id,
            "audio_path": r.audio_path,
            "transcript_path": r.transcript_path,
            "transcript_chars": r.transcript_chars,
            "duration": r.duration,
            "source_type": r.source_type,
            "status": r.status,
            "recorded_at": r.recorded_at.isoformat() if r.recorded_at else None,
        }
        for r in rows
    ]


@router.post("/extract")
async def extract(body: ExtractIn, session: AsyncSession = Depends(get_session)):
    """抽取入库。默认关闭（MEMOIR_LLM_ENABLED=0），未开时给出明确指引而非 500。"""
    pair_id = _require_pair(body.pair_id)
    if not ingest.LLM_ENABLED and not body.dry_run:
        raise HTTPException(
            status_code=409,
            detail="抽取默认关闭：需 owner 拍板 D1（口述原文是否外发云端）后设置 MEMOIR_LLM_ENABLED=1 并重启服务",
        )

    ids = body.recording_ids
    if not ids:
        # 默认只挑原始转写稿；二次加工存档（source_type=watch_archive）原文已丢失，
        # 要跑必须显式传 recording_ids，避免把摘要当原文再抽一遍。
        ids = [r[0] for r in (await session.execute(
            select(MemoirRecording.id).where(
                MemoirRecording.pair_id == pair_id,
                MemoirRecording.status == "transcribed",
                or_(MemoirRecording.source_type != "watch_archive",
                    MemoirRecording.source_type.is_(None)),
            ).limit(20)
        )).all()]
    if not ids:
        return {"pair_id": pair_id, "processed": 0, "note": "没有 status=transcribed 的录音"}

    results: List[Dict[str, Any]] = []
    for rid in ids:
        try:
            results.append(await ingest.ingest_recording(
                session, pair_id, rid, force=body.force, dry_run=body.dry_run
            ))
        except Exception as e:
            results.append({"recording_id": rid, "error": str(e)})
    return {
        "pair_id": pair_id,
        "processed": len(results),
        "created": sum(r.get("created", 0) for r in results),
        "results": results,
    }


# ── 时间线 ───────────────────────────────────────────────────────────────

@router.get("/timeline")
async def get_timeline(
    pair_id: int = Query(1),
    status: Optional[str] = None,
    include_pending: bool = False,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    chapter: Optional[str] = None,
    topic: Optional[str] = Query(None, description="主题（闭集 8 类），空=全部"),
    story_id: Optional[str] = None,
    person_id: Optional[str] = None,
    place_id: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
    sort: str = Query("time", description="time=按年代；recent=按最近讲的倒序"),
    session: AsyncSession = Depends(get_session),
):
    pair_id = _require_pair(pair_id)
    items = await timeline.list_timeline(
        session, pair_id,
        status=status, include_pending=include_pending,
        year_from=year_from, year_to=year_to, chapter=chapter,
        topic=topic, story_id=story_id,
        person_id=person_id, place_id=place_id,
        limit=min(limit, 500), offset=offset, sort=sort,
    )
    # 事件编号（EV-xxxx）贯穿记忆库：时间线 / 校对台 / 搜索结果都要能照着编号找
    from .memoir import partno
    ev = partno.ensure_events([x.get("id") for x in items])
    for x in items:
        x["pno"] = ev.get(x.get("id"), "")
    return {"pair_id": pair_id, "count": len(items), "items": items}


@router.get("/topics")
async def get_topics(
    pair_id: int = Query(1),
    include_pending: bool = True,
    session: AsyncSession = Depends(get_session),
):
    """主题清单 + 每类条数（图谱页筛选条用，只出有数据的类，顺序固定）。"""
    from .memoir import topics as topics_svc

    pair_id = _require_pair(pair_id)
    q = select(MemoirEvent.topic, func.count()).where(MemoirEvent.pair_id == pair_id)
    q = q.where(MemoirEvent.status.notin_(("archived", "merged", "invalid"))) if include_pending else q.where(
        MemoirEvent.status == "confirmed"
    )
    rows = (await session.execute(q.group_by(MemoirEvent.topic))).all()
    counts = {(t or ""): c for t, c in rows}
    total = sum(counts.values())
    out = [{"topic": t, "count": counts.get(t, 0)} for t in topics_svc.TOPICS if counts.get(t)]
    if counts.get(""):
        out.append({"topic": "", "count": counts[""], "unclassified": True})
    # closed_set：话题是闭集，合并下拉框的「并到哪」只能从这里选（外加手填一个）
    return {"pair_id": pair_id, "total": total, "counts": out,
            "closed_set": list(topics_svc.TOPICS)}


@router.get("/partnos")
async def get_partnos(pair_id: int = Query(1),
                      session: AsyncSession = Depends(get_session)):
    """零件号：主题 TH / 话题 TP / 节 SC / 事件 EV。只用于编排称呼，不进正文。

    所有号都落在 partnos.json：事件按 event id、主题/话题/节按标题锚，
    所以重排、改年份、合并/拖动节都不串号、不自动重排；新节点返回空串，
    只有手动点「刷新编号」调 POST /partnos/rebuild 才会重建。
    """
    from .memoir import partno, section_bind

    pair_id = _require_pair(pair_id)
    st = section_bind.structure()
    items = await section_bind.events_brief(session, pair_id)
    ev = partno.ensure_events([x.get("id") for x in items])
    # codes() 只按锚查已落盘的号，不随合并/拖动实时重排；新节点返回空串
    return {"pair_id": pair_id, **partno.codes(st, ev)}


class PartnoRebuildIn(BaseModel):
    pair_id: int = 1


@router.post("/partnos/rebuild")
async def rebuild_partnos(body: PartnoRebuildIn,
                          session: AsyncSession = Depends(get_session)):
    """手动「刷新编号」：按当前结构槽位重算 TH/TP/SC 并以锚 key 落盘，返回新号。

    除用户主动点按钮外，任何自动流程都不要调这个接口，否则编号会跟着结构变。
    """
    from .memoir import partno, section_bind

    pair_id = _require_pair(body.pair_id)
    st = section_bind.structure()
    items = await section_bind.events_brief(session, pair_id)
    ev = partno.ensure_events([x.get("id") for x in items])
    return {"pair_id": pair_id, **partno.rebuild(st, ev)}


async def _event_pair(session: AsyncSession, event_id: str) -> Optional[int]:
    row = (await session.execute(
        select(MemoirEvent.pair_id).where(MemoirEvent.id == event_id)
    )).first()
    return int(row[0]) if row else None


@router.get("/events/{event_id}")
async def get_event(event_id: str, request: Request, session: AsyncSession = Depends(get_session)):
    from .memoir import partno

    owner = await _event_pair(session, event_id)
    if owner is None:
        raise HTTPException(status_code=404, detail="事件不存在")
    await _check_pair_access(request, session, owner)
    detail = await timeline.get_event(session, event_id)
    if not detail:
        raise HTTPException(status_code=404, detail="事件不存在")
    detail["pno"] = partno.ensure_events([event_id]).get(event_id, "")
    return detail


@router.patch("/events/{event_id}")
async def patch_event(event_id: str, body: EventPatch, request: Request,
                      session: AsyncSession = Depends(get_session)):
    owner = await _event_pair(session, event_id)
    if owner is None:
        raise HTTPException(status_code=404, detail="事件不存在")
    await _check_pair_access(request, session, owner)
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    detail = await timeline.update_event(session, event_id, fields)
    if not detail:
        raise HTTPException(status_code=404, detail="事件不存在")
    return detail


@router.post("/events/{event_id}/status")
async def set_status(event_id: str, body: StatusIn, request: Request,
                     session: AsyncSession = Depends(get_session)):
    owner = await _event_pair(session, event_id)
    if owner is None:
        raise HTTPException(status_code=404, detail="事件不存在")
    await _check_pair_access(request, session, owner)
    try:
        detail = await timeline.set_event_status(session, event_id, body.status)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if not detail:
        raise HTTPException(status_code=404, detail="事件不存在")
    return detail


# ── 批量确认（调试台用：录一堆之后一条条点会崩溃）──────────────────────

class BulkStatusIn(BaseModel):
    pair_id: int = 1
    event_ids: Optional[List[str]] = None
    status: str = "confirmed"
    # 不传 event_ids 时：only_pending=true 只批量处理 pending，false 处理该 pair 全部
    only_pending: bool = True


@router.post("/events/bulk-status")
async def bulk_status(body: BulkStatusIn, session: AsyncSession = Depends(get_session)):
    pair_id = _require_pair(body.pair_id)
    if body.status not in ("pending", "confirmed", "conflict", "archived", "invalid"):
        raise HTTPException(status_code=422, detail="status 取值不合法")

    q = select(MemoirEvent).where(MemoirEvent.pair_id == pair_id)
    if body.event_ids:
        q = q.where(MemoirEvent.id.in_(body.event_ids))
    elif body.only_pending:
        q = q.where(MemoirEvent.status == "pending")
    rows = (await session.execute(q)).scalars().all()
    for e in rows:
        e.status = body.status
    await session.commit()
    return {"pair_id": pair_id, "updated": len(rows), "status": body.status}


# ── 名词纠错（2026-11-28 owner）──────────────────────────────────────
# owner 原话：「我还需要增加名词纠错，例如说人名叫错了。名词纠错是对所有事件
# 都适用的。名词纠错放在最顶上，是一个通用功能按键。」
#
# 和「事件纠错」的分工：
#   事件纠错 = 改某一条事件的某个字段（时间/地点/人物/原话…）；
#   名词纠错 = 一个词在所有地方一次改全：人名、地名、事件正文里的叫法。
# 所以这里要同时动 memoir_people / memoir_places 和事件文本。

class TermIn(BaseModel):
    old: str
    new: Optional[str] = None


TERM_TEXT_FIELDS = ("summary", "content", "original_quote", "story_title")


def _term_clean(s: Optional[str]) -> str:
    return (s or "").strip()


# ── 名词纠错：网页和手机共用同一套实现 ──────────────────────────────
# 🔴 2026-12-03：网页也要能纠错（强编辑在电脑上更方便），但 APP 接口只认
#    X-Memoir-Token，网页拿不到。所以把实现抽出来，网页走 pair_id、手机走 token，
#    两边调的是同一个函数——别名留痕和 terms.json 绝不能分叉。

async def _term_preview(session: AsyncSession, pair_id: int, old: str) -> dict:
    evs = (await session.execute(
        select(MemoirEvent).where(MemoirEvent.pair_id == pair_id).limit(2000)
    )).scalars().all()
    hit = [e for e in evs if any(old in (getattr(e, f) or "") for f in TERM_TEXT_FIELDS)]

    people = (await session.execute(
        select(MemoirPerson).where(
            MemoirPerson.pair_id == pair_id,
            MemoirPerson.name.like(f"%{old}%"),
        )
    )).scalars().all()
    places = (await session.execute(
        select(MemoirPlace).where(
            MemoirPlace.pair_id == pair_id,
            MemoirPlace.name.like(f"%{old}%"),
        )
    )).scalars().all()

    return {
        "old": old,
        "events": len(hit),
        "people": [p.name for p in people],
        "places": [p.name for p in places],
        "samples": [
            {"id": e.id, "summary": (e.summary or e.content or "")[:40]} for e in hit[:5]
        ],
    }



async def _term_replace(session: AsyncSession, pair_id: int, old: str, new: str) -> dict:
    if not old or not new:
        raise HTTPException(status_code=422, detail="「原来叫什么」和「改成什么」都要填")
    if old == new:
        raise HTTPException(status_code=422, detail="前后是同一个词，没得改")
    # 🔴 2026-12-08 实际事故：把「哥」改成「哥哥」，结果「表哥」变「表哥哥」、
    # 「哥哥」变「哥哥哥哥」，人物别名也被写成一个「哥」，之后所有带哥的话都命中同一个人。
    # 单字符是子串替换里最危险的一类，服务端必须也拦一道（网页和 APP 共用这里）。
    if len(old) < 2:
        raise HTTPException(status_code=422,
                            detail="单字不能替换：会误伤所有包含这个字的词。请填完整的名字或词组")

    # ① 人物改名（名里带这个词的都改，比如「张三」连带「张三的爸爸」；
    #    改名后撞上已存在的同名档案 → 合并，事件关联搬过去，不留两条重名档案）
    merged_person = 0
    renamed_person = 0
    people = (await session.execute(
        select(MemoirPerson).where(
            MemoirPerson.pair_id == pair_id, MemoirPerson.name.like(f"%{old}%")
        )
    )).scalars().all()
    for p in people:
        new_name = (p.name or "").replace(old, new)
        if not new_name or new_name == p.name:
            continue
        dup = (await session.execute(
            select(MemoirPerson).where(
                MemoirPerson.pair_id == pair_id,
                MemoirPerson.name == new_name,
                MemoirPerson.id != p.id,
            )
        )).scalars().first()
        if dup is None:
            p.name = new_name
            renamed_person += 1
            continue
        links = (await session.execute(
            select(MemoirEventPerson).where(MemoirEventPerson.person_id == p.id)
        )).scalars().all()
        for lk in links:
            exists = (await session.execute(
                select(MemoirEventPerson).where(
                    MemoirEventPerson.event_id == lk.event_id,
                    MemoirEventPerson.person_id == dup.id,
                )
            )).scalars().first()
            if exists is None:
                session.add(MemoirEventPerson(
                    event_id=lk.event_id, person_id=dup.id,
                    role=lk.role, is_primary=lk.is_primary,
                ))
            await session.delete(lk)
        await session.delete(p)
        merged_person += 1

    # ② 地点改名（同上，重名合并）
    merged_place = 0
    renamed_place = 0
    places = (await session.execute(
        select(MemoirPlace).where(
            MemoirPlace.pair_id == pair_id, MemoirPlace.name.like(f"%{old}%")
        )
    )).scalars().all()
    for pl in places:
        new_name = (pl.name or "").replace(old, new)
        if not new_name or new_name == pl.name:
            continue
        dup = (await session.execute(
            select(MemoirPlace).where(
                MemoirPlace.pair_id == pair_id,
                MemoirPlace.name == new_name,
                MemoirPlace.id != pl.id,
            )
        )).scalars().first()
        if dup is None:
            pl.name = new_name
            renamed_place += 1
            continue
        await session.execute(
            text("UPDATE memoir_events SET place_id = :new WHERE place_id = :old"),
            {"new": dup.id, "old": pl.id},
        )
        await session.delete(pl)
        merged_place += 1

    # ③ 事件文本里的叫法一起换（摘要/正文/原话/故事线标题）
    evs = (await session.execute(
        select(MemoirEvent).where(MemoirEvent.pair_id == pair_id).limit(2000)
    )).scalars().all()
    touched = 0
    for e in evs:
        changed = False
        for f in TERM_TEXT_FIELDS:
            v = getattr(e, f)
            if v and old in v:
                setattr(e, f, v.replace(old, new))
                changed = True
        if changed:
            touched += 1

    await session.commit()

    # ④ 记下这条纠错，否则下一批录音会把它顶回去（2026-12-02 实证）：
    #    这里改的只是「此刻库里的文本」，而抽取/成书读的是转写原文，
    #    原文里永远是旧名 → 新录音一进来又多出一条旧名字档。
    #    两件事：旧名进 aliases（抽取时按别名命中同一人）+ 写 terms.json（生成时换名）。
    alias_added = 0
    try:
        target = (await session.execute(
            select(MemoirPerson).where(
                MemoirPerson.pair_id == pair_id, MemoirPerson.name == new
            )
        )).scalars().first()
        if target is not None:
            aliases = list(target.aliases or [])
            if old not in aliases:
                aliases.append(old)
                target.aliases = aliases
                alias_added = 1
                await session.commit()
        terms.record(old, new)
    except Exception as exc:  # 留痕失败不该影响这次改名本身
        logger.warning(f"[term] 纠错留痕失败 {old}->{new}: {exc}")

    # ⑤ 已经写好的正文也跟着改（2026-12-09 补）：成稿 book.json 里内嵌的节正文、
    #    memoir_docs 的 content，以前都不在这个接口的范围，于是校对台改完、
    #    结构页里旧名照旧。刷一次是幂等的，改错一次改到位。
    swept = {"book": 0, "docs": 0}
    try:
        from .memoir import terms as terms_svc

        b = terms_svc.sweep_book()
        swept = {"book": b.get("sections") or 0, "docs": await _sweep_docs(session, pair_id)}
    except Exception as exc:
        logger.warning(f"[term] 刷现有正文失败 {old}->{new}: {exc}")

    return {
        "old": old,
        "new": new,
        "events": touched,
        "people_renamed": renamed_person,
        "people_merged": merged_person,
        "places_renamed": renamed_place,
        "places_merged": merged_place,
        "alias_added": alias_added,
        "swept": swept,
    }



@router.post("/app/event/term/preview")
async def app_term_preview(
    body: TermIn,
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """手机 APP：先看影响面。"""
    app = await _app_from_token(session, x_memoir_token or "")
    old = _term_clean(body.old)
    if not old:
        raise HTTPException(status_code=422, detail="要改的词不能为空")
    return await _term_preview(session, app.pair_id, old)


@router.post("/app/event/term/replace")
async def app_term_replace(
    body: TermIn,
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """手机 APP：真改。"""
    app = await _app_from_token(session, x_memoir_token or "")
    return await _term_replace(session, app.pair_id,
                               _term_clean(body.old), _term_clean(body.new))


@router.get("/term/rules")
async def web_term_rules(pair_id: int = Query(1),
                         session: AsyncSession = Depends(get_session)):
    """名词纠错页要看得见「已经改过哪些词」，否则改重复了都不知道。"""
    from sqlalchemy import select

    from .memoir import terms

    pair_id = _require_pair(pair_id)
    people = (await session.execute(
        select(MemoirPerson.name).where(MemoirPerson.pair_id == pair_id)
    )).scalars().all()
    places = (await session.execute(
        select(MemoirPlace.name).where(MemoirPlace.pair_id == pair_id)
    )).scalars().all()
    return {
        "rules": terms.load(),
        "people": sorted({p for p in people if p}),
        "places": sorted({p for p in places if p}),
    }


@router.post("/term/preview")
async def web_term_preview(
    body: TermIn,
    pair_id: int = Query(1),
    session: AsyncSession = Depends(get_session),
):
    """网页纠错预览：本机网页用 pair_id，不带 APP 凭证，逻辑与手机完全一致。"""
    pair_id = _require_pair(pair_id)
    old = _term_clean(body.old)
    if not old:
        raise HTTPException(status_code=422, detail="要改的词不能为空")
    return await _term_preview(session, pair_id, old)


@router.post("/term/replace")
async def web_term_replace(
    body: TermIn,
    pair_id: int = Query(1),
    session: AsyncSession = Depends(get_session),
):
    """网页纠错执行：与手机同函数，别名留痕 / terms.json 一起写。"""
    pair_id = _require_pair(pair_id)
    return await _term_replace(session, pair_id,
                               _term_clean(body.old), _term_clean(body.new))


# ── 人物 / 地点 ──────────────────────────────────────────────────────────
@router.get("/people")
async def get_people(
    pair_id: int = Query(1),
    status: Optional[str] = None,
    session: AsyncSession = Depends(get_session),
):
    pair_id = _require_pair(pair_id)
    return {"pair_id": pair_id, "items": await timeline.list_people(session, pair_id, status=status)}


@router.get("/people/{person_id}/events")
async def get_person_events(
    person_id: str,
    request: Request,
    include_pending: bool = False,
    session: AsyncSession = Depends(get_session),
):
    prow = (await session.execute(
        select(MemoirPerson.pair_id).where(MemoirPerson.id == person_id)
    )).first()
    if prow:
        await _check_pair_access(request, session, int(prow[0]))
    items = await timeline.person_events(session, person_id, include_pending=include_pending)
    from .memoir import partno
    ev = partno.ensure_events([x.get("id") for x in items])
    for x in items:
        x["pno"] = ev.get(x.get("id"), "")
    return {"person_id": person_id, "count": len(items), "items": items}


@router.get("/people/merge-candidates")
async def merge_candidates(
    pair_id: int = Query(1),
    threshold: float = 0.75,
    session: AsyncSession = Depends(get_session),
):
    """只出候选，不合并。人工确认后调 POST /people/merge。"""
    pair_id = _require_pair(pair_id)
    return {"pair_id": pair_id, "candidates": await merge.find_merge_candidates(session, pair_id, threshold=threshold)}


@router.post("/people/merge")
async def do_merge(body: MergeIn, session: AsyncSession = Depends(get_session)):
    try:
        return await merge.merge_people(session, body.keep_id, body.drop_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


class EventMergeIn(BaseModel):
    pair_id: int = 1
    keep_id: str
    drop_ids: List[str] = []


@router.post("/events/merge")
async def do_event_merge(body: EventMergeIn, session: AsyncSession = Depends(get_session)):
    """多条讲同一件事的事件并成一条：留 keep，其余标 merged（不删，可回溯）。"""
    _require_pair(body.pair_id)
    try:
        return await merge.merge_events(session, body.keep_id, body.drop_ids)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


class TopicMergeIn(BaseModel):
    pair_id: int = 1
    old: str
    new: str


@router.post("/topics/merge")
async def do_topic_merge(body: TopicMergeIn, session: AsyncSession = Depends(get_session)):
    """话题合并：把 old 整批改成 new。"""
    pair_id = _require_pair(body.pair_id)
    try:
        return await merge.merge_topics(session, pair_id, body.old, body.new)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/places")
async def get_places(pair_id: int = Query(1), session: AsyncSession = Depends(get_session)):
    pair_id = _require_pair(pair_id)
    rows = (await session.execute(
        select(MemoirPlace).where(MemoirPlace.pair_id == pair_id)
    )).scalars().all()
    return {"pair_id": pair_id, "items": [
        {"id": p.id, "name": p.name, "type": p.type, "note": p.note} for p in rows
    ]}


# ── 图谱 ─────────────────────────────────────────────────────────────────

@router.get("/graph")
async def get_graph(
    pair_id: int = Query(1),
    min_weight: int = 1,
    include_pending: bool = True,
    ego: bool = False,
    session: AsyncSession = Depends(get_session),
):
    """关系图谱。默认带上 pending 与 weight>=1，因为新用户数据少，
    卡到 confirmed/weight>=2 会得到一个空图，调试时看不出问题在哪。"""
    pair_id = _require_pair(pair_id)
    return await graph.build_graph(
        session, pair_id, min_weight=max(1, min_weight),
        include_pending=include_pending, ego=ego,
    )


@router.get("/graph/snapshots")
async def list_graph_snapshots(
    pair_id: int = Query(1), session: AsyncSession = Depends(get_session),
):
    """图谱的历史版本清单（每版带日期），供 APP 列表选择回看。"""
    pair_id = _require_pair(pair_id)
    return {"pair_id": pair_id, "items": await graph.list_snapshots(session, pair_id)}


@router.get("/graph/snapshots/{snapshot_id}")
async def get_graph_snapshot(
    snapshot_id: str, session: AsyncSession = Depends(get_session),
):
    """取某一版定格下来的完整图谱。"""
    d = await graph.get_snapshot(session, snapshot_id)
    if not d:
        raise HTTPException(status_code=404, detail="图谱快照不存在")
    return d


@router.post("/graph/snapshot")
async def save_graph_snapshot(
    pair_id: int = Query(1), note: Optional[str] = None,
    session: AsyncSession = Depends(get_session),
):
    """手动留存当前图谱（不依赖是否成文）。"""
    pair_id = _require_pair(pair_id)
    return await graph.save_snapshot(session, pair_id, note=note or "手动留存")


# ── 自传 ─────────────────────────────────────────────────────────────────

@router.get("/outline")
async def get_outline(pair_id: int = Query(1), session: AsyncSession = Depends(get_session)):
    pair_id = _require_pair(pair_id)
    chapters = await timeline.chapters_overview(session, pair_id)
    total = sum(c["event_count"] for c in chapters)
    return {"pair_id": pair_id, "confirmed_events": total, "chapters": chapters}


@router.post("/chapters/generate")
async def generate_chapter(body: ChapterIn, session: AsyncSession = Depends(get_session)):
    pair_id = _require_pair(body.pair_id)
    try:
        return await compose.generate_chapter(
            session, pair_id,
            chapter=body.chapter, event_ids=body.event_ids,
            title=body.title, style=body.style, word_count=body.word_count,
            use_style=body.use_style, detail_level=body.detail_level,
        )
    except PermissionError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


class BookIn(BaseModel):
    pair_id: int = 1
    chapter: Optional[str] = None
    event_ids: Optional[List[str]] = None
    title: Optional[str] = None
    style: str = "personal"
    use_style: bool = True


@router.post("/book/generate")
async def generate_book(body: BookIn, session: AsyncSession = Depends(get_session)):
    """写整本（万字级）——**入队后台跑**，返回 job，前端轮询进度。

    不能同步返回：上万字要分几段到几十段模型调用（几分钟），一次 HTTP 请求跑几分钟
    会被 Cloudflare 空闲超时掐断（和上传 502 同一个坑）。
    """
    pair_id = _require_pair(body.pair_id)
    if not ingest.LLM_ENABLED:
        raise HTTPException(status_code=409, detail="成文需要 LLM：设置 MEMOIR_LLM_ENABLED=1 并重启服务")
    from .memoir import jobs as jobs_svc
    try:
        job = await jobs_svc.enqueue(
            session, pair_id, "compose_book",
            {"chapter": body.chapter, "event_ids": body.event_ids,
             "title": body.title, "style": body.style, "use_style": body.use_style},
            priority=4,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {"job": job, "note": "已入队：整本按段生成，可在下方看进度"}


@router.get("/jobs/{job_id}")
async def get_one_job(job_id: str, request: Request, session: AsyncSession = Depends(get_session)):
    """单条任务状态（整本生成要轮询这个）。"""
    from .memoir import jobs as jobs_svc
    row = await jobs_svc.get_job(session, job_id)
    if not row:
        raise HTTPException(status_code=404, detail="任务不存在")
    await _check_pair_access(request, session, row.get("pair_id"))
    return row


@router.get("/styles")
async def list_styles(pair_id: int = Query(1), session: AsyncSession = Depends(get_session)):
    """可选文风清单 + 每种文风所需的画像是否就绪（前端下拉直接用）。

    口述版/书面版/本人风格分别依赖不同口径的画像，缺哪个就标 disabled，
    不让用户点了才发现报错。
    """
    pair_id = _require_pair(pair_id)
    st = await style_svc.stats(session, pair_id)
    scopes = st.get("scopes") or {}
    items = []
    for s in compose.styles_catalog():
        scope = s.get("scope")
        ready = True
        if scope:
            ready = bool((scopes.get(scope) or {}).get("ready")) and \
                    int((scopes.get(scope) or {}).get("version") or 0) > 0
        items.append({**s, "ready": ready})
    return {"pair_id": pair_id, "items": items,
            "scopes": scopes,
            "detail_level": "full"}


@router.post("/full/assemble")
async def assemble_full(pair_id: int = Query(1), title: str = "我的回忆录",
                        session: AsyncSession = Depends(get_session)):
    pair_id = _require_pair(pair_id)
    try:
        return await compose.assemble_full(session, pair_id, title=title)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/docs")
async def get_docs(pair_id: int = Query(1), doc_type: Optional[str] = None,
                   scope: str = "all", session: AsyncSession = Depends(get_session)):
    """scope: all=全部版本 / latest=每个标题只留最新版 / history=只看历史版。"""
    pair_id = _require_pair(pair_id)
    if scope not in ("all", "latest", "history"):
        scope = "all"
    return {
        "pair_id": pair_id,
        "scope": scope,
        "items": await compose.list_docs(session, pair_id, doc_type=doc_type, scope=scope),
    }


# ── 成书：结构 + 按目录装配（网页 #docs 页的「结构与生成」）──────────────
#
# 2026-12-07 之前，网页只能「写整本 / 写一章 / 拼全本」三个老按钮，
# 而真正在用的流水线是「录音 → 场景 → 誊清 → 按 _book/book.json 装配 → 入库 → 排版」。
# 这组接口把这套搬上网：前端拿到现状就能画结构树，点按钮就能跑同一套代码。

@router.get("/book/status")
async def book_status(pair_id: int = Query(1),
                      session: AsyncSession = Depends(get_session)):
    """现状：录音几条、切了几条、誊清几条、目录里挂了几节 + 最新成稿。"""
    from sqlalchemy import desc, select

    from core.models.db_models import MemoirDoc
    from .memoir import bookbuild

    pair_id = _require_pair(pair_id)
    st = bookbuild.status()
    row = (await session.execute(
        select(MemoirDoc).where(MemoirDoc.pair_id == pair_id,
                                MemoirDoc.doc_type == "book")
        .order_by(desc(MemoirDoc.created_at)).limit(1)
    )).scalars().first()
    st["latest"] = ({
        "id": row.id, "title": row.title, "version": row.version,
        "word_count": row.word_count,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    } if row else None)
    return st


class BookSyncIn(BaseModel):
    pair_id: int = 1
    mode: str = "full"          # full=新录音先切/誊清再装配；render=只按目录重拼
    title: Optional[str] = None


@router.post("/book/sync")
async def book_sync(body: BookSyncIn, session: AsyncSession = Depends(get_session)):
    """按 _book/book.json 装配成书并入库（入队，前端轮询 /jobs/{id}）。"""
    from .memoir import jobs as jobs_svc

    pair_id = _require_pair(body.pair_id)
    mode = body.mode if body.mode in ("full", "render") else "full"
    # 🔴 生成门禁（owner 2026-12-12）：结构里没录入的事件必须全部确认完才能出下一版。
    # 确认无效 = 移到错误事件库（status=invalid），不再计入；有效 = 并入某节正文。
    pending = await _invalid_pending(session, pair_id)
    if pending["count"]:
        codes = "、".join([c for c in (pending.get("codes") or []) if c][:8])
        raise HTTPException(
            status_code=409,
            detail=(f"还有 {pending['count']} 条结构里没录入的事件没确认"
                    f"（{codes}{'…' if pending['count'] > 8 else ''}）。"
                    "先到「未入编事件 → 结构里没录入」逐条判断：是别的事件的重复叙述就「⇄ 归并」，"
                    "确实不成立才「确认无效」，有誊清段也可「并入当前节」；处理完才能生成下一版。"))
    if mode == "full" and not ingest.LLM_ENABLED:
        raise HTTPException(status_code=409,
                            detail="增量更新要给新录音切场景、做誊清，需要 LLM：设 MEMOIR_LLM_ENABLED=1 后重启服务")
    job = await jobs_svc.enqueue(
        session, pair_id, "book_sync",
        {"mode": mode, "title": body.title or None}, priority=4)
    return {"job": job, "mode": mode}


class BookTextIn(BaseModel):
    pair_id: int = 1
    markdown: str = ""
    title: Optional[str] = None


@router.post("/book/save-text")
async def book_save_text(body: BookTextIn, session: AsyncSession = Depends(get_session)):
    """工作台「编辑正文」保存：md → 重建 book.json → 装配 → 入库 + 刷新网页版。

    为什么不用「改某一节」的接口：人改稿是整篇改（挪段、并节、改标题层级），
    逐节改对不上；整篇存完顺手按标题层级重建目录，结构和正文就不会打架。
    """
    from .memoir import bookbuild

    pair_id = _require_pair(body.pair_id)
    if len(body.markdown.strip()) < 50:
        raise HTTPException(status_code=422, detail="正文太短，没存")
    try:
        return await bookbuild.save_text(
            session, pair_id, body.markdown, title=body.title or "")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/book/md/current")
async def book_md_current(pair_id: int = Query(1)):
    """按**当前 book.json** 渲染成稿 md，给工作台正文编辑器「用当前结构载入」。

    以前编辑器只认最新成稿 doc；结构改了但还没重新生成时，一保存就把新节冲掉。
    这里是只读的，不改 book.json、不入库。
    """
    from .memoir import book, bookbuild

    _require_pair(pair_id)
    cfg = book.BookConfig.load(str(bookbuild.paths()["book"]))
    r = book.render(cfg, {})
    return {"markdown": r.markdown, "word_count": r.word_count,
            "chapters": r.chapter_count, "sections": r.section_count}


@router.get("/book/edit-stats")
async def book_edit_stats(pair_id: int = Query(1)):
    """B13 人工编辑量：按节统计字符改动，改得多的进 review_queue。"""
    from .memoir import edits as edits_svc

    _require_pair(pair_id)
    return edits_svc.stats(pair_id)


@router.get("/book/coverage-report")
async def book_coverage_report(pair_id: int = Query(1)):
    """B13 每节素材覆盖报告：节正文 vs 素材场景的数字/专名覆盖与归因分。"""
    from .memoir import edits as edits_svc

    _require_pair(pair_id)
    return edits_svc.coverage_report(pair_id)


# ── 结构设计器：章节树 + 节→事件绑定（2026-12-08）──────────────────────
# 用户原话：「章节部分我要能自主检查、确认和编辑，然后再按当前章节更新全文。」
# 结构真源仍是 book.json；绑定单独存 section_events.json，互不覆盖。

@router.get("/book/structure")
async def book_structure(pair_id: int = Query(1),
                         session: AsyncSession = Depends(get_session)):
    """章/组/节树 + 每节正文、已绑事件与候选事件。"""
    from .memoir import section_bind
    _require_pair(pair_id)
    return section_bind.structure()


# ── 章节冻结（2026-12-12）──────────────────────────────────────────────
# owner：「这个章节整理完之后要有冻结章节功能，以后我的录音就是下一个章节了，
#         我一次只处理一个章节。」
# 冻结 = 该章只读（结构 / 绑定 / 素材锚都不许自动改），工作章切到下一个未冻结章。

@router.get("/book/freeze")
async def book_freeze_status(pair_id: int = Query(1)):
    """每章冻结状态 + 当前工作章（第一个未冻结章）。"""
    from .memoir import chapter_lock

    _require_pair(pair_id)
    return {"pair_id": pair_id, **chapter_lock.status()}


class BookFreezeIn(BaseModel):
    pair_id: int = 1
    chapter: str = ""
    frozen: bool = True
    next_title: str = ""      # 冻的是最后一个未冻结章时，顺手开下一阶段（章名）


@router.post("/book/freeze")
async def book_freeze(body: BookFreezeIn,
                      session: AsyncSession = Depends(get_session)):
    """冻结 / 解冻一章。

    冻结前提：这一章没整理完不许冻 —— 「待确认无效」必须清零，否则冻完那些事件
    就成了谁都不管的孤儿（既不在活动章范围、也没人确认）。要解冻随时可以。

    阶段流程（owner）：「第一章冻结之后进入第二章阶段，第二章全部完成冻结，
    整个 pipeline 的一切都进入第三章。」所以冻掉最后一个未冻结章时，顺手把下一
    阶段建出来 —— 章不由人随手增删，只由「冻结本章」往前推一格。
    """
    from .memoir import (bookbuild, chapter_lock, rechapter as rechapter_svc,
                         section_bind)

    pair_id = _require_pair(body.pair_id)
    raw = section_bind._read_json(bookbuild.paths()["book"], {})
    chapters = raw.get("chapters") or []
    # 先验章名，再谈整没整理完 —— 否则给个不存在的章名，报的却是「还没整理完」，看不懂
    if body.chapter not in chapter_lock.chapter_titles(chapters):
        raise HTTPException(status_code=422,
                            detail=f"book.json 里没有「{body.chapter}」这一章")
    if body.frozen:
        pending = await _invalid_pending(session, pair_id)
        if pending["count"]:
            codes = "、".join([c for c in (pending.get("codes") or []) if c][:8])
            raise HTTPException(
                status_code=409,
                detail=(f"这一章还没整理完：还有 {pending['count']} 条结构里没录入的事件没确认"
                        f"（{codes}{'…' if pending['count'] > 8 else ''}）。"
                        "先把它们逐条确认无效或并入正文，再冻结。"))
    try:
        chapter_lock.set_frozen(body.chapter, bool(body.frozen), chapters)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    created = ""
    if body.frozen:
        # 全冻结了就开下一阶段；名字由人给（默认「第N章」），之后章名只读
        left = [ch for ch in chapters
                if isinstance(ch, list) and ch and str(ch[0]) not in chapter_lock.records()]
        if not left:
            idx = len(chapters) + 1
            name = (body.next_title or "").strip() or \
                f"第{rechapter_svc._cn_num(idx)}章"
            try:
                section_bind.save_structure(chapters + [[name, [["", []]]]], None)
                created = name
            except ValueError as e:
                raise HTTPException(status_code=422, detail=f"开下一阶段失败：{e}")

    st = chapter_lock.status()
    return {"pair_id": pair_id, **st, "created": created,
            "structure": section_bind.structure()}


class StructureSaveIn(BaseModel):
    pair_id: int = 1
    chapters: List[Any]
    bindings: Optional[Dict[str, Any]] = None


@router.post("/book/structure/save")
async def book_structure_save(body: StructureSaveIn):
    """保存章节树（改名 / 排序 / 改正文）；绑定按节标题带入，不丢。"""
    from .memoir import section_bind
    _require_pair(body.pair_id)
    try:
        return section_bind.save_structure(body.chapters, body.bindings)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


class SectionMergeIn(BaseModel):
    pair_id: int = 1
    keep_sid: str
    drop_sids: List[str] = []
    keep_title: str = ""          # 标题双校验：sid 是槽位号，删节后会被顶替
    drop_titles: List[str] = []


@router.post("/book/sections/merge")
async def book_section_merge(body: SectionMergeIn):
    """节合并：同章内把若干节并入 keep 节，正文拼接、绑定合并去重。"""
    _require_pair(body.pair_id)
    try:
        return merge.merge_sections(body.pair_id, body.keep_sid, body.drop_sids,
                                    body.keep_title, body.drop_titles)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/book/events")
async def book_events(pair_id: int = Query(1),
                      session: AsyncSession = Depends(get_session)):
    """结构设计器右侧候选池：confirmed 事件的精简字段。"""
    from .memoir import section_bind
    pair_id = _require_pair(pair_id)
    return {"pair_id": pair_id, "items": await section_bind.events_brief(session, pair_id)}


# 正文里「没录进去」的收录档：这三档才算结构设计丢掉的事件
MISSING_COVERAGE = ("none", "no_scene", "no_recording")


def _adjudicated_ids() -> set:
    """owner 已裁定「正文里确实收录、只是录音链路断了」的事实 id。

    这类事实 status 仍是 confirmed（不能被改成 invalid，否则从检索/统计消失），
    但 coverage 只认「录音→场景→认领」链路，会把它们误报成「没进正文」挡住门禁。
    裁定清单落在 _book/fact_adjudicated.json，可回溯、可撤销（删条目即恢复追问）。
    """
    import json as _json
    from .memoir import bookbuild
    try:
        d = _json.loads((bookbuild.book_dir() / "fact_adjudicated.json").read_text(encoding="utf-8"))
        return {str(k) for k in (d.get("items") or {})}
    except Exception:
        return set()


async def _coverage_items(session: AsyncSession, pair_id: int):
    """已确认事件 + 事件号 + 正文收录状态。体检 / 未入编 / 生成门禁共用一份口径。"""
    from core.database import engine
    from .memoir import material as material_svc, partno, section_bind

    items = await section_bind.events_brief(session, pair_id)
    ev = partno.ensure_events([x.get("id") for x in items])
    async with engine.connect() as conn:
        rows = (await conn.execute(text(
            "SELECT event_id, recording_id FROM memoir_event_recordings"
        ))).all()
    rid_map = {r[0]: r[1] for r in rows if r[0]}
    rids: Dict[str, List[str]] = {}
    for r in rows:
        if r[0] and r[1]:
            rids.setdefault(str(r[0]), []).append(str(r[1]))
    for x in items:
        x["rids"] = rids.get(str(x.get("id"))) or []
    cov = material_svc.coverage(items, rid_map)
    by_id = {x.get("id"): x for x in (cov.get("events") or [])}
    for x in items:
        x["pno"] = ev.get(x.get("id"), "")
        c = by_id.get(x.get("id")) or {}
        x["coverage"] = c.get("coverage") or "no_recording"
        x["claimed_by"] = c.get("claimed_by") or []
        x["missing_scenes"] = c.get("missing_scenes") or []
        x["rid"] = c.get("rid") or rid_map.get(x.get("id")) or ""
    return items, cov


def _frozen_sections() -> set:
    """已冻结章下的节标题集合（这些节里的事件不再追问）。"""
    from .memoir import chapter_lock

    try:
        return set(chapter_lock.frozen_section_titles())
    except Exception:
        return set()


def _sealed(item: Dict[str, Any], frozen: set) -> bool:
    """这条事件的正文落在已冻结章里 —— 已经成书并封存，不该再算「没录入」。"""
    return any(str(c) in frozen for c in (item.get("claimed_by") or []))


async def _invalid_pending(session: AsyncSession, pair_id: int) -> Dict[str, Any]:
    """结构里没录入、还没被确认无效的事件 —— 生成下一版之前必须清零。

    只算「当前工作章」范围：落在已冻结章里的事件不再追问（owner：
    「我一次只处理一个章节」，冻结章出过书了，缺的也认了）。
    """
    items, _cov = await _coverage_items(session, pair_id)
    frozen = _frozen_sections()
    adjudicated = _adjudicated_ids()
    pending = [x for x in items
               if (x.get("coverage") or "no_recording") in MISSING_COVERAGE
               and not _sealed(x, frozen)
               and str(x.get("id")) not in adjudicated]
    pending.sort(key=lambda x: (str(x.get("chapter") or ""), str(x.get("pno") or "")))
    return {"count": len(pending), "items": pending,
            "codes": [x.get("pno") or "" for x in pending[:20]],
            "sealed": sum(1 for x in items
                          if (x.get("coverage") or "no_recording") in MISSING_COVERAGE
                          and _sealed(x, frozen))}


@router.get("/book/unbound-events")
async def book_unbound_events(pair_id: int = Query(1),
                              session: AsyncSession = Depends(get_session)):
    """未入编事件：confirmed 事件里没被任何节正式绑定的，分「真漏掉」与「仅候选」两档。

    2026-12-12 修正口径：只看绑定表会把「正文里已经写了、只是没绑事件」也报成真漏掉
    （实测 EV-0013 / EV-0012 的 coverage=full 却出现在 never 里）。这里补挂正文收录
    状态，让面板能区分「没绑定」和「真没进书」两件事。

    `invalid_pending` = 结构设计里真正没录入的（待确认无效）；`in_text_unbound` =
    正文已收录、只差绑定台账。前端按这两块展示，不再靠绑定表猜。
    """
    from .memoir import section_bind

    pair_id = _require_pair(pair_id)
    section_bind.structure()               # 与 /partnos 同口径：零件号按当前结构锚落盘
    items, _cov = await _coverage_items(session, pair_id)
    result = section_bind.unbound_events(items)
    frozen = _frozen_sections()
    # 冻结章的绑定台账不再维护：它出过书了，面板只服务「当前工作章」
    if frozen:
        result["never"] = [x for x in (result.get("never") or [])
                           if not _sealed(x, frozen)]
        result["candidate_only"] = [x for x in (result.get("candidate_only") or [])
                                    if not _sealed(x, frozen)]
        result["counts"] = {
            "never": len(result["never"]),
            "candidate_only": len(result["candidate_only"]),
            "bound": (result.get("counts") or {}).get("bound", 0),
        }
        result["sealed_skipped"] = len(items) - sum(
            1 for x in items if not _sealed(x, frozen))
    out = list(result.get("never") or []) + list(result.get("candidate_only") or [])
    # 注意：待确认无效要按**全部已确认事件**算，不能只看未绑定 —— 绑了但正文没写进去的
    # 也算「结构里丢掉」（实测有 6 条这种），否则门禁 17 条、面板只列 11 条，对不上。
    adjudicated = _adjudicated_ids()
    invalid_pending = [x for x in items
                       if (x.get("coverage") or "no_recording") in MISSING_COVERAGE
                       and not _sealed(x, frozen)
                       and str(x.get("id")) not in adjudicated]
    invalid_pending.sort(key=lambda x: (str(x.get("chapter") or ""), str(x.get("pno") or "")))
    in_text = [x for x in out
               if (x.get("coverage") or "no_recording") not in MISSING_COVERAGE]
    tally: Dict[str, int] = {}
    for x in out:
        k = x.get("coverage") or "no_recording"
        tally[k] = tally.get(k, 0) + 1
    return {"pair_id": pair_id, **result,
            "invalid_pending": invalid_pending, "in_text_unbound": in_text,
            "coverage_counts": tally}


class InvalidConfirmIn(BaseModel):
    pair_id: int = 1
    event_ids: List[str] = []


@router.post("/book/invalid/confirm")
async def book_invalid_confirm(body: InvalidConfirmIn,
                               session: AsyncSession = Depends(get_session)):
    """确认这些事件无效 → 整体移入错误事件库（status=invalid，软删除、保溯源）。

    只接受显式 id 列表，不提供「全库一键」——每条都该被人看过。
    """
    pair_id = _require_pair(body.pair_id)
    ids = [str(x) for x in (body.event_ids or []) if x]
    if not ids:
        raise HTTPException(status_code=422, detail="event_ids 不能为空")
    rows = (await session.execute(
        select(MemoirEvent).where(MemoirEvent.pair_id == pair_id,
                                  MemoirEvent.id.in_(ids))
    )).scalars().all()
    for e in rows:
        e.status = "invalid"
    await session.commit()

    # 顺手清掉绑定表里的悬挂 id：事件进了错误库，就不该再挂/候在任何节上
    from .memoir import section_bind
    binds = section_bind.load_bindings()
    touched = False
    for rec in (binds.get("sections") or {}).values():
        if not isinstance(rec, dict):
            continue
        old_b = list(rec.get("bound") or [])
        new_b = [x for x in old_b if str(x) not in ids]
        if len(new_b) != len(old_b):
            rec["bound"] = new_b
            touched = True
        old_c = list(rec.get("candidates") or [])
        new_c = [x for x in old_c
                 if not (isinstance(x, dict) and str(x.get("event_id")) in ids)]
        if len(new_c) != len(old_c):
            rec["candidates"] = new_c
            touched = True
    if touched:
        section_bind.save_bindings(binds)

    left = await _invalid_pending(session, pair_id)
    return {"pair_id": pair_id, "updated": len(rows),
            "left": left["count"], "codes": left["codes"]}


@router.get("/book/invalid-pending")
async def book_invalid_pending(pair_id: int = Query(1),
                               session: AsyncSession = Depends(get_session)):
    """生成门禁：结构里没录入、尚未确认无效的事件。前端生成前一版前先查它。"""
    pair_id = _require_pair(pair_id)
    return {"pair_id": pair_id, **await _invalid_pending(session, pair_id)}


@router.get("/book/coverage")
async def book_coverage(pair_id: int = Query(1),
                        session: AsyncSession = Depends(get_session)):
    """正文收录盘点：明确哪些事件/话题还没进正文（2026-12-10）。

    正文本是文学化改写，字面匹配不可靠；走「事件 → recording_id →
    scenes.json 里该 rid 的场景段 → 有没有被某节认领」这条链路。
    一段录音对应多段场景，要整组都认领才算 full。
    """
    from core.database import engine

    from .memoir import material as material_svc, partno, section_bind

    pair_id = _require_pair(pair_id)
    items = await section_bind.events_brief(session, pair_id)
    async with engine.connect() as conn:
        rows = (await conn.execute(text(
            "SELECT event_id, recording_id FROM memoir_event_recordings"
        ))).all()
    rid_map = {r[0]: r[1] for r in rows if r[0]}      # event_id → recording_id
    rids: Dict[str, List[str]] = {}
    for r in rows:
        if r[0] and r[1]:
            rids.setdefault(str(r[0]), []).append(str(r[1]))
    ev = partno.ensure_events([x.get("id") for x in items])
    for x in items:
        x["rid"] = rid_map.get(x.get("id")) or ""
        x["rids"] = rids.get(str(x.get("id"))) or []
        x["pno"] = ev.get(x.get("id"), "")
    return {"pair_id": pair_id, **material_svc.coverage(items, rid_map)}


@router.get("/book/timeline/audit")
async def book_timeline_audit(pair_id: int = Query(1),
                              ci: Optional[int] = Query(None),
                              session: AsyncSession = Depends(get_session)):
    """时间轴体检（**只读，不写任何文件**）。

    owner 2026-12-12：「最重要的是没有时间顺序，和我口述的从前向后的顺序差别很多。
    很多没有定义时间的都需要按我口述的先后顺序来。」

    结论先说：**节的位置就是口述时间线，任何自动整理都不许动它。**
    曾经做过「按事件 topic 重排话题」，实测把 59 节切成 34 个碎片（事件 topic 只有
    「玩的事情 / 上学读书 / 吃穿住行 / 家与亲人…」8 个粗类，跟人手排的
    「出生 / 学龄前 / 住过的地方 / 小学 / 玩…」是两套体系），已废掉写盘能力。

    这个接口只回答三个问题：
    ① 每个话题的年份跨度是多少（含几节没时间）；
    ② 哪几节的时间**倒挂**（比前面那节更早）—— 这类才是真要人看一眼的；
    ③ 哪些节完全没有时间，只能按口述顺序安放。
    """
    from .memoir import bookbuild, chapter_lock, section_bind

    pair_id = _require_pair(pair_id)
    raw = section_bind._read_json(bookbuild.paths()["book"], {})
    chapters = raw.get("chapters") or []
    if not chapters:
        raise HTTPException(status_code=409, detail="book.json 里还没有章")

    if isinstance(ci, int) and 0 <= ci < len(chapters):
        idx = ci
    else:
        act = chapter_lock.active_chapter(chapters)
        idx = act["ci"] if act else 0
    ch = chapters[idx]
    frozen = str(ch[0]) in chapter_lock.records()

    binds = section_bind.load_bindings()
    ids = set()
    for rec in (binds.get("sections") or {}).values():
        if isinstance(rec, dict):
            ids.update(str(x) for x in (rec.get("bound") or []))
    ev: Dict[str, Any] = {}
    if ids:
        rows = (await session.execute(
            select(MemoirEvent.id, MemoirEvent.year_start, MemoirEvent.month_start,
                   MemoirEvent.time_precision)
            .where(MemoirEvent.id.in_(ids))
        )).all()
        ev = {str(r[0]): (r[1], r[2], r[3]) for r in rows}

    flat = []                       # [(话题名, 节标题, 正文)]
    for grp in ch[1] or []:
        if not isinstance(grp, list) or len(grp) < 2:
            continue
        for sec in grp[1] or []:
            if isinstance(sec, list) and sec:
                flat.append((str(grp[0] or ""), str(sec[0]),
                             sec[1] if len(sec) > 1 and isinstance(sec[1], str) else ""))

    per_topic: Dict[str, Dict[str, Any]] = {}
    undated: List[Dict[str, Any]] = []
    off_order: List[Dict[str, Any]] = []
    prev = None                     # 上一个有年份的节
    for i, (topic, title, body) in enumerate(flat, 1):
        bound = (binds.get("sections", {}).get(title) or {}).get("bound") or []
        years = [(ev[str(b)][0], ev[str(b)][1] or 0) for b in bound
                 if str(b) in ev and ev[str(b)][0]]
        cur = min(years) if years else None
        row = per_topic.setdefault(topic, {"topic": topic, "sections": 0, "chars": 0,
                                           "year_from": None, "year_to": None,
                                           "undated": 0})
        row["sections"] += 1
        row["chars"] += len(body)
        if cur:
            if row["year_from"] is None or cur[0] < row["year_from"]:
                row["year_from"] = cur[0]
            if row["year_to"] is None or cur[0] > row["year_to"]:
                row["year_to"] = cur[0]
            if prev and cur[0] < prev["year"]:
                off_order.append({"index": i, "section": title, "topic": topic,
                                  "year": cur[0], "prev_section": prev["section"],
                                  "prev_year": prev["year"],
                                  "gap": prev["year"] - cur[0]})
            prev = {"section": title, "year": cur[0], "topic": topic}
        else:
            row["undated"] += 1
            undated.append({"index": i, "section": title, "topic": topic})

    return {
        "pair_id": pair_id, "ci": idx, "chapter": str(ch[0]), "frozen": frozen,
        "groups": len(per_topic), "sections": len(flat),
        "chars": sum(len(x[2]) for x in flat),
        "topics": list(per_topic.values()),
        "off_order": off_order, "undated": undated,
        "advice": ("倒挂 = 这一节的时间比前一节更早，多半是口述时插叙/回补，"
                   "要不要挪由人定；无时间的节按口述先后放在原处即可。"),
    }


class BookRecapIn(BaseModel):
    pair_id: int = 1
    mode: str = "group"   # group 组升章 / stage 按人生阶段 / year 按年份段
    dry: bool = False


@router.post("/book/rechapter")
async def book_rechapter(body: BookRecapIn):
    """章节识别：把「全书只有第一章」重排成按内容分章（只动 chapters 这一层）。"""
    from .memoir import rechapter as rechapter_svc
    pair_id = _require_pair(body.pair_id)
    try:
        return await rechapter_svc.rechapter(pair_id, mode=body.mode, dry=body.dry)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=409, detail=f"章节识别失败：{e}")


class BookArrangeIn(BaseModel):
    pair_id: int = 1
    force: bool = False


@router.post("/book/arrange/suggest")
async def book_arrange_suggest(body: BookArrangeIn):
    """B5 自动编排建议：话题分组 + 口语句标题 + 章归属（只写 arrange_suggestions.json，不动书）。"""
    from .memoir import arrange as arrange_svc
    _require_pair(body.pair_id)
    try:
        return arrange_svc.suggest(body.pair_id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=409, detail=f"编排建议失败：{e}")


@router.post("/book/arrange/apply")
async def book_arrange_apply(body: BookArrangeIn):
    """B5 把编排建议写进 book.json（写前备份 .bak-arrange；已有目录需 force=true）。"""
    from .memoir import arrange as arrange_svc
    _require_pair(body.pair_id)
    try:
        return arrange_svc.apply_suggestions(body.pair_id, force=body.force)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=409, detail=f"编排写盘失败：{e}")


class BookMaterialsIn(BaseModel):
    pair_id: int = 1

@router.post("/book/materials/rebuild")
async def book_materials_rebuild(body: BookMaterialsIn):
    """素材归因：按正文把 53 节重新认到 scenes.json 的誊清段上（节 ← 场景）。

    这是「按节重写」真正的燃料。事件库只是摘要，细节不在里面——所以绑定事件
    绑不上不是匹配算法差，是源头选错了。归因只写 section_materials.json，
    不动 book.json，也不动 section_events.json。
    """
    from .memoir import material as material_svc
    _require_pair(body.pair_id)
    try:
        r = material_svc.build(write=True)
    except Exception as e:
        raise HTTPException(status_code=409, detail=f"素材归因失败：{e}")
    return {k: r.get(k) for k in ("sections_total", "sections_with_scene", "scenes_used",
                                  "scenes_total", "mean_score", "need_review", "method")}


async def _sweep_docs(session, pair_id: int) -> int:
    """成稿正文（memoir_docs.content）也按术语表刷一遍，读网页才不会露旧名。"""
    from .memoir import terms

    mapping = terms.load()
    if not mapping:
        return 0
    docs = (await session.execute(
        select(MemoirDoc).where(MemoirDoc.pair_id == pair_id)
    )).scalars().all()
    touched = 0
    for d in docs:
        txt = d.content or ""
        new, hits = terms.apply(txt, mapping)
        if hits:
            d.content = new
            touched += 1
    if touched:
        await session.commit()
    return touched


@router.post("/book/terms/sweep")
async def book_terms_sweep(body: BookMaterialsIn,
                           session: AsyncSession = Depends(get_session)):
    """把校对台的术语表刷进「已经写好的文本」：book.json 节正文/标题 + 成稿正文。

    校对台原来只改事件文本，成稿与结构页照旧露旧名（owner：「校对台应该对
    文本回忆录之外都要生效」）。这里是把账补平的那一下，可反复点，幂等。
    """
    from .memoir import terms

    pair_id = _require_pair(body.pair_id)
    book = terms.sweep_book()
    docs = await _sweep_docs(session, pair_id)
    return {
        "pair_id": pair_id,
        "rules": len(terms.load()),
        "book": book,
        "docs": docs,
    }


class SectionFromSceneIn(BaseModel):
    pair_id: int = 1
    bi: int
    si: int
    ci: Optional[int] = None      # 挂到第几章；不给就挂最后一章（最近的一段时光）
    title: str = ""               # 不给就用场景标题


@router.post("/book/section/from-scene")
async def book_section_from_scene(body: SectionFromSceneIn):
    """把一段「没进结构」的录音誊清补成一节：标题取场景标题，正文取誊清原文。

    这是「结构里找不到游泳」的正解 —— 素材一直在（13-0 农行路口的简易泳池、
    14-0 厂里游泳池学游泳），是装配时没挂进任何节，不是录音丢了。
    """
    from .memoir import (bookbuild, chapter_lock, material as material_svc,
                         section_bind, terms as terms_svc)

    pair_id = _require_pair(body.pair_id)
    scenes = {(s["bi"], s["si"]): s for s in material_svc.load_scenes()}
    sc = scenes.get((body.bi, body.si))
    if not sc:
        raise HTTPException(status_code=404, detail=f"没有场景 {body.bi}-{body.si}")
    body_text, _hits = terms_svc.apply(sc["text"])       # 补进来的正文也要过术语表
    raw = section_bind._read_json(bookbuild.paths()["book"], {})
    chapters = raw.get("chapters") or []
    if not chapters:
        raise HTTPException(status_code=409, detail="book.json 里还没有章")
    # 🔴 新录音只进「当前工作章」= 第一个未冻结章（owner：「以后我的录音就是下一个章节」）。
    # 以前默认挂最后一章，冻结后就落到最老的那一章去了。
    frozen_set = set(chapter_lock.records().keys())
    active_ci = next((i for i, ch in enumerate(chapters)
                      if isinstance(ch, list) and ch and str(ch[0]) not in frozen_set),
                     len(chapters) - 1)
    ci = body.ci if isinstance(body.ci, int) and 0 <= body.ci < len(chapters) else active_ci

    # 自动找位置：拿「同一段录音抽出的事件」+ 誊清正文，去比节的标题+正文。
    # 只用誊清正文比是不够的 —— 「厂里游泳池学游泳」跟哪一节都只有 0.03 分，
    # 而它同一段录音的事件里写着「除了乒乓球和滑旱冰，还有游泳」，那句才连得上第七章。
    # 实测 7 段漏素材：4 段 0.35~0.53（对），3 段 0.04~0.09（词汇完全不重叠）。
    # 所以设门槛，认不准就明说，不硬塞到某个看起来沾边的章里。
    CONF = 0.15

    async def _auto_place():
        """返回 (定位, 分数)；分数低于 CONF 就当没认出来。"""
        try:
            import numpy as np
            from sklearn.feature_extraction.text import TfidfVectorizer

            flat = []
            for c_i, ch in enumerate(chapters):
                # 冻结章不参与落位：新节不许塞进定稿的章里
                if not (isinstance(ch, list) and ch) or str(ch[0]) in frozen_set:
                    continue
                for g_i, g in enumerate(ch[1] or []):
                    for s_i, s in enumerate(g[1] or []):
                        flat.append((c_i, g_i, s_i, str(s[0]), str(s[1] or "")))
            if not flat:
                return None, 0.0
            query = f"{sc['title']}\n{sc['text']}"
            try:
                from sqlalchemy import text as _sql

                from core.database import engine
            except Exception:
                _sql = None
                engine = None
            if _sql is not None and engine is not None:
                try:
                    async def _ev():
                        async with engine.connect() as conn:
                            rows = (await conn.execute(_sql(
                                "SELECT COALESCE(e.summary,'') || ' ' || COALESCE(e.content,'') || ' ' "
                                "|| COALESCE(e.story_title,'') FROM memoir_events e "
                                "JOIN memoir_event_recordings r ON r.event_id = e.id "
                                "WHERE r.recording_id = :rid"
                            ), {"rid": sc["rid"]})).all()
                        return " ".join(r[0] for r in rows if r[0])
                    ev_text = await _ev()
                    if ev_text:
                        query = query + "\n" + ev_text
                except Exception:
                    pass
            corpus = [f"{t}\n{b}" for *_, t, b in flat] + [query]
            X = TfidfVectorizer(analyzer="char", ngram_range=(2, 3), min_df=1).fit_transform(corpus)
            sim = (X[:-1] @ X[-1].T).toarray().ravel()
            k = int(np.argmax(sim))
            return flat[k], float(sim[k])
        except Exception:
            return None, 0.0

    place, place_score, placed_after, confidence = None, 0.0, "", "manual"
    if not (isinstance(body.ci, int) and 0 <= body.ci < len(chapters)):
        got, score = await _auto_place()
        place_score = score                # 低置信也要把真实分数报出来，别显示 0%
        if got and score >= CONF:
            place, confidence = got, "high"

    if place:
        ci, gi, si_after, after_title, _ = place
        groups = chapters[ci][1] or []
        secs = groups[gi][1] or []
        title = (body.title or sc["title"] or "新的一节").strip()
        if any(str(x[0]) == title for x in secs):
            title = f"{title}（{body.bi}-{body.si}）"
        secs.insert(si_after + 1, [title, body_text])
        groups[gi][1] = secs
        chapters[ci][1] = groups
        placed_after = after_title
    else:
        groups = chapters[ci][1] or []
        if not groups:
            raise HTTPException(status_code=409, detail="这一章里还没有组")
        gi = 0
        secs = groups[gi][1] or []
        title = (body.title or sc["title"] or "新的一节").strip()
        if any(str(x[0]) == title for x in secs):
            title = f"{title}（{body.bi}-{body.si}）"
        secs.append([title, body_text])
        groups[gi][1] = secs
        chapters[ci][1] = groups
    raw["chapters"] = chapters
    if str(chapters[ci][0]) in frozen_set:
        raise HTTPException(
            status_code=409,
            detail=f"「{chapters[ci][0]}」已冻结，新录音不能补进冻结章；换一章或先解冻。")
    section_bind._atomic_write(bookbuild.paths()["book"], raw)
    try:
        material_svc.build(write=True)                   # 归因跟着刷新，漏的那段就归位了
    except Exception:
        pass
    return {"pair_id": pair_id, "title": title, "chapter": chapters[ci][0],
            "placed_after": placed_after, "place_score": round(place_score, 3),
            "confidence": confidence,
            "chars": len(body_text), "structure": section_bind.structure()}


class SectionClaimSceneIn(BaseModel):
    pair_id: int = 1
    bi: int
    si: int
    sid: str                      # 目标节槽位号 c{ci}-g{gi}-s{si}
    title: str                    # 双校验：sid 会被重排顶替，标题不符就拒


@router.post("/book/section/claim-scene")
async def book_section_claim_scene(body: SectionClaimSceneIn):
    """把一段 orphan 誊清并进**已有**的节（2026-12-10）。

    和 /book/section/from-scene 的区别：那个是新建一节，这个是把誊清正文
    追加到目标节末尾，并让该场景被这节认领、从 orphan 列表消失。
    sid 是槽位号，物理删/插节后会被顶替，所以同时带 title 做双校验
    （同 merge_sections 的做法），不符就 422 让用户刷新。
    """
    import re as _re

    from .memoir import (bookbuild, chapter_lock, material as material_svc,
                         section_bind, terms as terms_svc)

    pair_id = _require_pair(body.pair_id)
    scenes = {(s["bi"], s["si"]): s for s in material_svc.load_scenes()}
    sc = scenes.get((body.bi, body.si))
    if not sc:
        raise HTTPException(status_code=404, detail=f"没有场景 {body.bi}-{body.si}")
    body_text, _hits = terms_svc.apply(sc["text"])       # 并进来的正文也要过术语表

    raw = section_bind._read_json(bookbuild.paths()["book"], {})
    chapters = raw.get("chapters") or []

    m = _re.fullmatch(r"c(\d+)-g(\d+)-s(\d+)", (body.sid or "").strip())
    if not m:
        raise HTTPException(status_code=422, detail="sid 格式不对，应为 c{章}-g{组}-s{节}")
    ci, gi, si = (int(x) for x in m.groups())
    if not (0 <= ci < len(chapters)):
        raise HTTPException(status_code=422, detail="sid 指向的章不存在")
    groups = chapters[ci][1] or []
    if not (0 <= gi < len(groups)):
        raise HTTPException(status_code=422, detail="sid 指向的组不存在")
    secs = groups[gi][1] or []
    if not (0 <= si < len(secs)):
        raise HTTPException(status_code=422, detail="sid 指向的节不存在")
    sec = secs[si]
    if str(sec[0]) != body.title:
        raise HTTPException(status_code=422,
                            detail=f"节标题与 sid 不符：{body.sid} 是「{sec[0]}」，请刷新后重试")

    # 冻结章的节不许再往里追加正文（append 等于改冻结章）
    chapter_lock.guard_sections([body.title])

    old = sec[1] if isinstance(sec[1], str) else ""
    added_chars = 0
    if body_text and body_text not in old:               # 整段已在正文里就不重复加
        sec[1] = (old.rstrip() + "\n\n" + body_text) if old.strip() else body_text
        added_chars = len(body_text)

    try:
        section_bind.save_structure(chapters, None)
        claimed = material_svc.claim_scene(body.bi, body.si, body.title)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    return {"pair_id": pair_id, "title": body.title, "sid": body.sid,
            "added_chars": added_chars, "total_chars": len(sec[1]),
            "orphans_left": claimed["orphans_left"],
            "structure": section_bind.structure()}


class SectionBindIn(BaseModel):
    pair_id: int = 1
    updates: Dict[str, Any]


@router.post("/book/section-events")
async def book_section_events_save(body: SectionBindIn):
    """手工校正节→事件绑定，只写绑定表，不动正文。"""
    from .memoir import section_bind
    pair_id = _require_pair(body.pair_id)
    try:
        out = section_bind.update_bindings(pair_id, body.updates)
        return {"pair_id": pair_id, "sections": out.get("sections", {})}
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.post("/book/section-events/auto-match")
async def book_section_events_auto(body: SectionBindIn,
                                   session: AsyncSession = Depends(get_session)):
    """按当前章节结构重算候选与自动绑定（手工确认标记保留在前端，重算后需重新确认）。"""
    from .memoir import section_bind
    pair_id = _require_pair(body.pair_id)
    events = await section_bind.events_brief(session, pair_id)
    try:
        out = section_bind.auto_match(events)
    except Exception as e:
        raise HTTPException(status_code=409, detail=f"自动匹配失败：{e}")
    return {"pair_id": pair_id, "sections": out.get("sections", {})}


class BookRewriteIn(BaseModel):
    pair_id: int = 1
    style: str = "personal"


@router.post("/book/rewrite")
async def book_rewrite(body: BookRewriteIn, session: AsyncSession = Depends(get_session)):
    """按当前章节结构逐节重写全文（入队）：保留章/组/节，只换正文文笔。"""
    from .memoir import jobs as jobs_svc
    pair_id = _require_pair(body.pair_id)
    if not ingest.LLM_ENABLED:
        raise HTTPException(status_code=409, detail="重写需要 LLM：设 MEMOIR_LLM_ENABLED=1 后重启服务")
    job = await jobs_svc.enqueue(
        session, pair_id, "book_rewrite", {"style": body.style}, priority=4)
    return {"job": job, "note": "已入队：按章节逐节重写，结构保留"}


@router.get("/docs/{doc_id}")
async def get_doc(doc_id: str, request: Request, session: AsyncSession = Depends(get_session)):
    d = await compose.get_doc(session, doc_id)
    if not d:
        raise HTTPException(status_code=404, detail="文档不存在")
    await _check_pair_access(request, session, d.get("pair_id"))
    return d


@router.post("/docs/{doc_id}/export")
async def export_doc(doc_id: str, request: Request, session: AsyncSession = Depends(get_session)):
    d = await compose.get_doc(session, doc_id)
    if not d:
        raise HTTPException(status_code=404, detail="文档不存在")
    await _check_pair_access(request, session, d.get("pair_id"))
    path = export.export_doc(d)
    row = (await session.execute(select(MemoirDoc).where(MemoirDoc.id == doc_id))).scalar_one_or_none()
    if row:
        row.content_path = path
        await session.commit()
    return {"doc_id": doc_id, "path": path}


# ── 网页版书稿（2026-12-06）──────────────────────────────────────────────
# owner 原话：「回忆录文本也做成网页的形式吧，目录超链接到章节。手机和电脑显示也方便。」
# 一个自包含 HTML：不拉外部 CSS/JS/字体，手机浏览器、电脑浏览器、发给别人都能直接开。
# 目录口径与 build_outline 完全一致（都按 #~#### 标题），不再出现手机上 47、网页上 49。

def _doc_to_html(d: Dict[str, Any]) -> str:
    from .memoir import web as web_svc

    created = (d.get("created_at") or "")[:10]
    bits = []
    if created:
        bits.append(created)
    if d.get("word_count"):
        bits.append(f"{d['word_count']} 字")
    if d.get("version"):
        bits.append(f"第 {d['version']} 版")
    return web_svc.render_html(
        content=d.get("content") or "",
        title=d.get("title") or "回忆录",
        subtitle="口述整理",
        meta=" · ".join(bits),
    )


@router.get("/docs/{doc_id}/html", response_class=HTMLResponse)
async def get_doc_html(doc_id: str, request: Request, session: AsyncSession = Depends(get_session)):
    """某一版书稿的可读网页（目录可跳转）。"""
    d = await compose.get_doc(session, doc_id)
    if not d:
        raise HTTPException(status_code=404, detail="文档不存在")
    await _check_pair_access(request, session, d.get("pair_id"))
    return HTMLResponse(_doc_to_html(d))


# ── 印刷版排版 / 导出 PDF（2026-12-07）─────────────────────────────────
# owner 原话：「网页工作台要能实现打印版排版编辑，导出 PDF」。
# 版式参数在 print_book.SPEC 里定义，前端按 spec 自动生成控件，不写死。
class PrintIn(BaseModel):
    doc_id: str
    settings: Optional[Dict[str, Any]] = None
    save: bool = False
    previews: bool = True     # 顺手出逐页 PNG，供网页预览（手机也能看）


class PrintSaveIn(BaseModel):
    doc_id: str
    settings: Dict[str, Any]


class PrintProfileIn(BaseModel):
    name: str
    settings: Dict[str, Any]


@router.post("/print/save")
async def print_save(body: PrintSaveIn):
    """只落盘版式参数、不重排 PDF —— 网页改参数时的自动保存走这条。"""
    return {"saved": True,
            "settings": print_book.save_settings(body.doc_id, body.settings)}


@router.get("/print/profiles")
async def print_profiles():
    """已保存的具名版式，供网页「读取选择」。"""
    return {"profiles": print_book.list_profiles()}


@router.post("/print/profiles")
async def print_profile_save(body: PrintProfileIn):
    return print_book.save_profile(body.name, body.settings)


@router.delete("/print/profiles/{name}")
async def print_profile_delete(name: str):
    if not print_book.delete_profile(name):
        raise HTTPException(status_code=404, detail="没有这套版式")
    return {"deleted": name}


@router.get("/print/options")
async def print_options(doc_id: Optional[str] = None):
    """版式参数定义（前端按它生成控件）+ 该文档已保存的设置。"""
    cfg = print_book.load_settings(doc_id) if doc_id else print_book.defaults()
    spec = []
    for key, (dflt, lo, hi, label) in print_book.SPEC.items():
        if isinstance(dflt, bool):
            kind = "bool"
        elif isinstance(dflt, (int, float)):
            kind = "number"
        else:
            kind = "text"
        spec.append({"key": key, "label": label, "type": kind,
                     "min": lo, "max": hi, "default": dflt,
                     "step": print_book.STEP.get(
                         key, 0.5 if isinstance(dflt, float) else 1)})
    return {"settings": cfg, "spec": spec,
            "papers": [{"key": k, "label": v[1]} for k, v in print_book.PAPERS.items()],
            "families": [{"key": k, "label": v[1], "css": v[2]}
                         for k, v in print_book.FAMILIES.items()],
            "head_follow": print_book.HEAD_FOLLOW}


@router.post("/print/render")
async def print_render(body: PrintIn, session: AsyncSession = Depends(get_session)):
    """按当前版式参数排一版 PDF（相同参数直接命中缓存，约 1 秒）。"""
    d = await compose.get_doc(session, body.doc_id)
    if not d:
        raise HTTPException(status_code=404, detail="文档不存在")
    # A5 印刷模式先把装订边强制镜像，再落盘 / 排版，保证网页显示与实际 PDF 一致
    cfg = print_book.book_print_config(
        print_book.normalize(body.settings or print_book.load_settings(body.doc_id)))
    if body.save:
        print_book.save_settings(body.doc_id, cfg)
    title = d.get("title") or "回忆录"

    from starlette.concurrency import run_in_threadpool
    try:
        pdf, pages, key = await run_in_threadpool(
            print_book.render_pdf, d.get("content") or "", title, cfg)
        if body.previews:
            shots = await run_in_threadpool(print_book.page_images, pdf, key)
        else:
            shots = []
    except Exception as e:  # noqa: BLE001 - 排版错误要把原因带回前端
        logger.exception("印刷版排版失败 doc=%s", body.doc_id)
        raise HTTPException(status_code=422, detail=f"排版失败：{e}") from e
    impose = None
    if cfg.get("a5_book"):
        src_pdf = print_book.CACHE / f"{key}.pdf"
        src_n = print_book._pages(src_pdf)
        nums = print_book.page_order(cfg, src_n)
        impose = {
            "mode": "a5_book",
            "order": [x + 1 if x >= 0 else 0 for x in nums],   # 0 = 空白位
            "sides": pages,                 # PDF 页数＝纸张的面数
            "sheets": (pages + 1) // 2,     # 双面打印后的 A4 张数
            "duplex": "短边翻转（书籍式）",
        }
    out_name = "我的回忆录-A4双页A5印刷版.pdf" if cfg.get("a5_book") else "我的回忆录-印刷版.pdf"
    return {"doc_id": body.doc_id, "settings": cfg, "pages": pages,
            "kb": max(1, pdf.stat().st_size // 1024),
            "url": f"/api/ai/memoir/print/file/{pdf.name}",
            "download_url": f"/api/ai/memoir/print/file/{pdf.name}?download=1",
            "download_name": out_name,
            "impose": impose,
            "pages_url": [f"/api/ai/memoir/print/page/{n}" for n in shots]}


@router.get("/print/page/{name}")
async def print_page(name: str):
    """预览用的单页 PNG。"""
    import re as _re

    from fastapi.responses import FileResponse
    if not _re.fullmatch(r"[0-9a-f]{20}_p\d{1,3}\.png", name):
        raise HTTPException(status_code=404, detail="找不到这一页")
    p = print_book.CACHE / name
    if not p.exists():
        raise HTTPException(status_code=404, detail="预览已过期，请重新排版")
    return FileResponse(str(p), media_type="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})


@router.get("/print/file/{name}")
async def print_file(name: str, download: bool = False):
    """取排好的 PDF：默认内联（预览），download=1 走另存。"""
    import re as _re

    from fastapi.responses import FileResponse
    # 排版产物可能是原版、奇偶边距修正版(_eo)、旧横版拼版(_2up)或 A4 双页 A5 印刷版(_a5book)
    if not _re.fullmatch(r"[0-9a-f]{20}(?:_eo|_2up|_a5book)?\.pdf", name):
        raise HTTPException(status_code=404, detail="找不到这个 PDF")
    p = print_book.CACHE / name
    if not p.exists():
        raise HTTPException(status_code=404, detail="PDF 已过期，请重新生成")
    if download:
        filename = ("我的回忆录-A4双页A5印刷版.pdf" if name.endswith("_a5book.pdf")
                    else "我的回忆录-印刷版.pdf")
        return FileResponse(str(p), media_type="application/pdf", filename=filename)
    return FileResponse(str(p), media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{name}"'})


@router.get("/book/html", response_class=HTMLResponse)
async def get_book_html(
    doc_id: Optional[str] = None,
    pair_id: Optional[int] = None,
    session: AsyncSession = Depends(get_session),
):
    """最新一版书稿的网页；不带 pair_id 就取全库最新一版 book。

    手机浏览器直接开 /api/ai/memoir/book/html 就能读，不用装 App。
    """
    if doc_id:
        d = await compose.get_doc(session, doc_id)
    else:
        stmt = select(MemoirDoc).where(MemoirDoc.doc_type == "book")
        if pair_id:
            stmt = stmt.where(MemoirDoc.pair_id == pair_id)
        row = (await session.execute(
            stmt.order_by(MemoirDoc.created_at.desc()).limit(1)
        )).scalars().first()
        if not row:
            raise HTTPException(status_code=404, detail="还没有成书版本")
        d = await compose.get_doc(session, row.id)
    if not d:
        raise HTTPException(status_code=404, detail="文档不存在")
    return HTMLResponse(_doc_to_html(d))


# ═════════════════════════════════════════════════════════════════════════
# 文笔训练（个人语料 → 可执行写作约束）
# 默认训练源是录音原话；本组接口用于补充上传日记/文章并蒸馏画像
# ═════════════════════════════════════════════════════════════════════════

class SampleIn(BaseModel):
    pair_id: int = 1
    content: str
    kind: str = "diary"
    title: Optional[str] = None
    written_at: Optional[str] = None
    source: str = "upload"


class DistillIn(BaseModel):
    pair_id: int = 1
    policy: Optional[str] = None
    scope: str = "both"      # both=融合 / voice=口述版 / text=书面版


@router.get("/style/stats")
async def style_stats(pair_id: int = Query(1), session: AsyncSession = Depends(get_session)):
    pair_id = _require_pair(pair_id)
    return {"pair_id": pair_id, **await style_svc.stats(session, pair_id)}


@router.get("/style/samples")
async def list_style_samples(
    pair_id: int = Query(1),
    kind: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
):
    pair_id = _require_pair(pair_id)
    return {"pair_id": pair_id, **await style_svc.list_samples(
        session, pair_id, kind=kind, limit=min(limit, 200), offset=offset)}


@router.post("/style/samples")
async def add_style_sample(body: SampleIn, session: AsyncSession = Depends(get_session)):
    pair_id = _require_pair(body.pair_id)
    written_at = None
    if body.written_at:
        try:
            written_at = datetime.fromisoformat(body.written_at.replace("Z", "+00:00"))
        except Exception:
            written_at = None
    try:
        return await style_svc.add_sample(
            session, pair_id, body.content, kind=body.kind, title=body.title,
            written_at=written_at, source=body.source or "upload",
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/style/samples/{sample_id}")
async def get_style_sample(sample_id: str, request: Request,
                           session: AsyncSession = Depends(get_session)):
    from core.models.db_models import MemoirStyleSample
    prow = (await session.execute(
        select(MemoirStyleSample.pair_id).where(MemoirStyleSample.id == sample_id)
    )).first()
    if prow:
        await _check_pair_access(request, session, int(prow[0]))
    s = await style_svc.get_sample(session, sample_id)
    if not s:
        raise HTTPException(status_code=404, detail="样本不存在")
    return s


@router.delete("/style/samples/{sample_id}")
async def delete_style_sample(
    sample_id: str,
    pair_id: int = Query(1),
    session: AsyncSession = Depends(get_session),
):
    pair_id = _require_pair(pair_id)
    ok = await style_svc.delete_sample(session, pair_id, sample_id)
    if not ok:
        raise HTTPException(status_code=404, detail="样本不存在")
    return {"deleted": sample_id}


@router.get("/style/profile")
async def get_style_profile(pair_id: int = Query(1), session: AsyncSession = Depends(get_session)):
    pair_id = _require_pair(pair_id)
    return {
        "pair_id": pair_id,
        "latest": await style_svc.latest(session, pair_id),
        # 三套口径各一版：口述版/书面版/融合版并排给前端，缺的返回 None
        "profiles": {
            "both": await style_svc.latest(session, pair_id, "both"),
            "voice": await style_svc.latest(session, pair_id, "voice"),
            "text": await style_svc.latest(session, pair_id, "text"),
        },
        "versions": await style_svc.list_versions(session, pair_id),
        "stats": await style_svc.stats(session, pair_id),
    }


@router.post("/style/distill")
async def distill_style(body: DistillIn, session: AsyncSession = Depends(get_session)):
    """同步蒸馏一版画像（语料不多时几秒钟；样本很多请用后台任务）。

    scope=voice 只吃录音原话（口述版）；text 只吃日记书信（书面版）；both 融合。
    """
    pair_id = _require_pair(body.pair_id)
    if not ingest.LLM_ENABLED:
        raise HTTPException(
            status_code=409,
            detail="文笔蒸馏需要 LLM：设置 MEMOIR_LLM_ENABLED=1 并重启服务",
        )
    try:
        return await style_svc.distill(session, pair_id, policy=body.policy, scope=body.scope)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))


# ── 检索 / 自检 ──────────────────────────────────────────────────────────

@router.get("/search")
async def search_api(
    pair_id: int = Query(1),
    q: str = Query("", min_length=0),
    include_pending: bool = True,
    limit: int = 50,
    session: AsyncSession = Depends(get_session),
):
    pair_id = _require_pair(pair_id)
    raw = (q or "").strip()
    from .memoir import partno

    # 直接搜事件编号：EV-0284 反查 event id，连错误事件库（invalid）也能翻出来
    if raw.upper().startswith("EV-") and raw[3:].strip().isdigit():
        eid = partno.event_id_by_code(raw)
        if eid:
            row = (await session.execute(
                select(MemoirEvent).where(MemoirEvent.pair_id == pair_id,
                                          MemoirEvent.id == eid)
            )).scalar_one_or_none()
            if row:
                detail = await timeline.get_event(session, eid) or {}
                detail["pno"] = raw.upper()
                return {"pair_id": pair_id, "q": raw, "count": 1, "items": [detail]}
        return {"pair_id": pair_id, "q": raw, "count": 0, "items": []}

    items = await search.search_events(
        session, pair_id, q, include_pending=include_pending, limit=min(limit, 200)
    )
    ev = partno.ensure_events([x.get("id") for x in items])
    for x in items:
        x["pno"] = ev.get(x.get("id"), "")
    return {"pair_id": pair_id, "q": q, "count": len(items), "items": items}


@router.get("/stats")
async def stats(pair_id: int = Query(1), session: AsyncSession = Depends(get_session)):
    pair_id = _require_pair(pair_id)

    async def _count(model, *where):
        return int((await session.execute(
            select(func.count()).select_from(model).where(*where)
        )).scalar() or 0)

    return {
        "pair_id": pair_id,
        # 重复上传折叠后的副本不算有效录音（2026-11-27）：同一段曾传 6 次，
        # 5 条 status=duplicate 只是事故凭证，不该计入条数/分钟。
        "recordings": await _count(
            MemoirRecording, MemoirRecording.pair_id == pair_id,
            MemoirRecording.status != "duplicate"),
        "events": await _count(MemoirEvent, MemoirEvent.pair_id == pair_id),
        "events_confirmed": await _count(
            MemoirEvent, MemoirEvent.pair_id == pair_id, MemoirEvent.status == "confirmed"),
        "events_pending": await _count(
            MemoirEvent, MemoirEvent.pair_id == pair_id, MemoirEvent.status == "pending"),
        "events_invalid": await _count(
            MemoirEvent, MemoirEvent.pair_id == pair_id, MemoirEvent.status == "invalid"),
        "people": await _count(MemoirPerson, MemoirPerson.pair_id == pair_id),
        "places": await _count(MemoirPlace, MemoirPlace.pair_id == pair_id),
        "docs": await _count(MemoirDoc, MemoirDoc.pair_id == pair_id),
        "llm_enabled": ingest.LLM_ENABLED,
        "style": await style_svc.stats(session, pair_id),
    }


# ═════════════════════════════════════════════════════════════════════════
# 用户 APP 入口（每个老人一个 APP、一个专属端口）
# 鉴权：X-Memoir-Token → memoir_apps.upload_token → 反查 pair_id
# 数据一律落 app 对应的 pair，APP 换端口/换设备不影响已存回忆
# ═════════════════════════════════════════════════════════════════════════

APP_ROOT = Path(__file__).resolve().parents[2]
AUDIO_DIR = APP_ROOT / "data" / "01_raw_upload" / "audio_wav"
TRANSCRIPT_DIR = APP_ROOT / "data" / "02_preprocess_cache" / "asr_temp"


async def _app_from_token(session: AsyncSession, token: str):
    from .memoir import apps as apps_svc
    app = await apps_svc.resolve_by_token(session, token)
    if not app:
        raise HTTPException(status_code=401, detail="无效或已停用的上传凭证")
    return app


@router.get("/app/profile")
async def app_profile(
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """APP 启动时拉配置：这是谁的回忆录、走哪条通道、已积累多少素材。"""
    from .memoir import apps as apps_svc
    app = await _app_from_token(session, x_memoir_token or "")
    await apps_svc.touch(session, app)
    return {
        "app": apps_svc.app_brief(app),
        "usage": await apps_svc.app_usage(session, app.pair_id),
        "llm_enabled": ingest.LLM_ENABLED,
    }


@router.get("/app/version")
async def app_version():
    """APP 更新检查（2026-12-14 A14）：读双端唯一版本源 version.json。"""
    import json as _json
    import os as _os
    env_file = _os.getenv("MEMOIR_APP_VERSION_FILE")
    cand = [Path(env_file)] if env_file else []
    root = Path(__file__).resolve().parents[2]
    cand.append(root.parent / "projects" / "android" / "MemoirApp" / "version.json")
    for f in cand:
        try:
            if f.is_file():
                d = _json.loads(f.read_text(encoding="utf-8"))
                return {
                    "versionName": d.get("versionName", ""),
                    "versionCode": int(d.get("versionCode", 0)),
                    "notes": d.get("notes", ""),
                }
        except Exception:
            continue
    raise HTTPException(status_code=404, detail="版本信息未配置")


@router.post("/app/log")
async def app_log_upload(
    body: AppLogIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """APP 一键回传运行日志（2026-12-14 A11）：按凭证归属 pair 落盘，每个 pair 留最近 20 份。"""
    token = request.headers.get("x-memoir-token")
    if not token:
        raise HTTPException(status_code=401, detail="需要登录凭证")
    app = await _app_from_token(session, token)
    txt = (body.text or "")[:200_000]
    base = (Path(__file__).resolve().parents[2] / "data" / "08_logs_audit"
            / "memoir_app_logs" / f"pair_{app.pair_id}")
    base.mkdir(parents=True, exist_ok=True)
    kind = "crash" if body.kind == "crash" else "log"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    f = base / f"{stamp}_{kind}.log"
    f.write_text(txt, encoding="utf-8")
    for old in sorted(base.glob("*.log"))[:-20]:
        old.unlink(missing_ok=True)
    return {"ok": True, "saved": f.name, "chars": len(txt)}


@router.get("/app/sync/summary")
async def app_sync_summary(
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """数据同步中心：一次给出「电脑端」的全量摘要，供手机和自己的缓存对比。

    🔴 2026-11-27 用户要求：手机端存的都是文本、体积不大；要能看到两边
    事件条数/时间、文学文本列表、记忆图谱，默认看手机端，点一键同步才拉电脑的。

    这里只做「读数摘要」，不写任何东西、不触发生成/整理（那些是上行写操作，
    另有各自的入口）。手机拿到后自己决定要不要同步。
    """
    from .memoir import apps as apps_svc
    app = await _app_from_token(session, x_memoir_token or "")
    pid = app.pair_id

    async def _count(model, *where):
        return int((await session.execute(
            select(func.count()).select_from(model).where(*where)
        )).scalar() or 0)

    def _iso(dt):
        return dt.isoformat() if dt else None

    # 事件：条数 + 最近「录入时间」（= 关联录音时间，不是整理入库时间）
    ev_total = await _count(MemoirEvent, MemoirEvent.pair_id == pid)
    ev_confirmed = await _count(
        MemoirEvent, MemoirEvent.pair_id == pid, MemoirEvent.status == "confirmed")
    ev_pending = await _count(
        MemoirEvent, MemoirEvent.pair_id == pid, MemoirEvent.status == "pending")
    # 最近录入时间同样排除 duplicate：重复副本的 recorded_at 与原记录相同，
    # 但口径上「有效录音」才算数，避免同步中心显示被重复记录带偏。
    latest_rec = (await session.execute(
        select(func.max(MemoirRecording.recorded_at)).where(
            MemoirRecording.pair_id == pid,
            MemoirRecording.status != "duplicate",
        )
    )).scalar()

    # 文学文本：列表（最新在前）+ 时间
    doc_rows = (await session.execute(
        select(MemoirDoc).where(MemoirDoc.pair_id == pid)
        .order_by(MemoirDoc.created_at.desc()).limit(50)
    )).scalars().all()
    docs = [{
        "id": d.id, "title": d.title, "version": d.version,
        "word_count": d.word_count or 0, "created_at": _iso(d.created_at),
        "doc_type": d.doc_type,
    } for d in doc_rows]

    # 记忆图谱：节点/边数（用现成 build_graph，口径与手机一致）
    g = await graph.build_graph(session, pid, min_weight=1, include_pending=True, ego=False)
    gstats = g.get("stats", {})

    return {
        "pair_id": pid,
        "events": {
            "total": ev_total, "confirmed": ev_confirmed, "pending": ev_pending,
            "latest_recorded_at": _iso(latest_rec),
        },
        "docs": {"total": await _count(MemoirDoc, MemoirDoc.pair_id == pid), "items": docs},
        "graph": {
            "people": gstats.get("people", 0),
            "edges": gstats.get("edges", 0),
            "events": gstats.get("events", 0),
        },
        "people": await _count(MemoirPerson, MemoirPerson.pair_id == pid),
        # 与 /stats 同口径：重复上传折叠后的副本不计入有效录音条数
        "recordings": await _count(
            MemoirRecording, MemoirRecording.pair_id == pid,
            MemoirRecording.status != "duplicate"),
        "server_time": datetime.utcnow().isoformat(),
    }


@router.get("/app/doc/status")
async def app_doc_status(
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """回忆录页顶部状态：最后一次录音 / 最后一次成文 / 之后又录了多少字。

    为什么单独一个轻量接口、不塞进 /app/sync/summary：
      回忆录页一进去就要这三行字，而 sync/summary 会跑 build_graph（重）；
      为了三行提示去建一张图不划算。
    """
    app = await _app_from_token(session, x_memoir_token or "")
    pid = app.pair_id

    def _iso(dt):
        return dt.isoformat() if dt else None

    # ① 最后一次有效录音（duplicate 只是同一段的重复副本，不算新内容）
    last_rec = (await session.execute(
        select(func.max(MemoirRecording.recorded_at)).where(
            MemoirRecording.pair_id == pid,
            MemoirRecording.status != "duplicate",
            MemoirRecording.recorded_at.isnot(None),
        )
    )).scalar()

    # ② 最后一次文学回忆录（任何 doc_type 的最新一版）
    last_doc = (await session.execute(
        select(MemoirDoc).where(MemoirDoc.pair_id == pid)
        .order_by(MemoirDoc.created_at.desc()).limit(1)
    )).scalars().first()

    # ③ 成文之后又录了多少字
    # 🔴 recorded_at 是本地墙上时间（录音文件名时间），doc.created_at 是 UTC naive。
    #    中国固定 UTC+8（无夏令时），换算后再比，否则会把「成文前录的」错算成「之后录的」。
    chars_after = 0
    recs_after = 0
    conds = [
        MemoirRecording.pair_id == pid,
        MemoirRecording.status != "duplicate",
    ]
    skip = bool(last_doc) and not last_doc.created_at  # 成过文但生成时间缺失：宁可不猜
    if not skip:
        if last_doc:
            conds.append(MemoirRecording.recorded_at > last_doc.created_at + timedelta(hours=8))
        row = (await session.execute(
            select(func.coalesce(func.sum(MemoirRecording.transcript_chars), 0),
                   func.count(MemoirRecording.id)).where(*conds)
        )).first()
        chars_after = int((row[0] if row else 0) or 0)
        recs_after = int((row[1] if row else 0) or 0)

    # ④ 事件提取：最后一次抽出入库的时刻 + 成文之后新抽了多少件事 / 多少字
    # owner 2026-11-28 的口径：「我要知道事件提取最新时间戳和文本回忆录时间戳，
    # 它们之间差了多少事件字数」——所以这里给的是**事件**口径，不是录音口径。
    last_extract = (await session.execute(
        select(func.max(MemoirEvent.created_at)).where(MemoirEvent.pair_id == pid)
    )).scalar()

    ev_count_after = 0
    ev_chars_after = 0
    if last_doc and last_doc.created_at:
        ev_row = (await session.execute(
            select(func.count(MemoirEvent.id),
                   func.coalesce(func.sum(func.length(MemoirEvent.summary)), 0))
            .where(
                MemoirEvent.pair_id == pid,
                MemoirEvent.created_at > last_doc.created_at,
            )
        )).first()
        ev_count_after = int((ev_row[0] if ev_row else 0) or 0)
        ev_chars_after = int((ev_row[1] if ev_row else 0) or 0)
    elif not last_doc:
        # 还没成过文：所有事件都算「待成文」素材
        ev_row = (await session.execute(
            select(func.count(MemoirEvent.id),
                   func.coalesce(func.sum(func.length(MemoirEvent.summary)), 0))
            .where(MemoirEvent.pair_id == pid)
        )).first()
        ev_count_after = int((ev_row[0] if ev_row else 0) or 0)
        ev_chars_after = int((ev_row[1] if ev_row else 0) or 0)

    # ⑤ 转写队列：还有几段没转完（用户在等 ASR 时看这个）
    asr_pending = int((await session.execute(
        select(func.count(MemoirRecording.id)).where(
            MemoirRecording.pair_id == pid,
            MemoirRecording.status.in_(("asr_pending", "transcribing", "uploaded")),
        )
    )).scalar() or 0)

    return {
        "pair_id": pid,
        # 所有时间都按「本地墙上时间」返回（recorded_at 本来就是，其它 UTC 字段 +8），
        # 让 APP 端直接显示，不必各自再算时区。
        "last_recording_at": _iso(last_rec),
        "asr_pending": asr_pending,
        "last_extract_at": _iso(last_extract + timedelta(hours=8)) if last_extract else None,
        "last_doc_at": _iso(last_doc.created_at + timedelta(hours=8)) if last_doc else None,
        "last_doc_title": last_doc.title if last_doc else None,
        "last_doc_version": last_doc.version if last_doc else None,
        "last_doc_word_count": (last_doc.word_count or 0) if last_doc else 0,
        # 录音口径（保留，记录页统计用）
        "chars_since_doc": chars_after,
        "recordings_since_doc": recs_after,
        # 事件口径（回忆录页主展示）
        "events_since_doc": ev_count_after,
        "event_chars_since_doc": ev_chars_after,
        "server_time": datetime.utcnow().isoformat(),
    }


class AppTextIn(BaseModel):
    text: str
    recorded_at: Optional[str] = None
    duration: int = 0
    note: Optional[str] = None
    # memoir=当回忆素材走抽取；style_sample=只当文笔训练样本，不进时间线
    kind: str = "memoir"
    sample_kind: str = "diary"
    title: Optional[str] = None


def _write_transcript(app_id: str, text: str, recorded_at: Optional[str],
                      audio_file: Optional[str] = None) -> str:
    """按项目现有转写稿格式落盘，保证 read_transcript() 能原样读回。"""
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = TRANSCRIPT_DIR / app_id / f"app_{ts}_{uuid.uuid4().hex[:8]}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    head = [
        "---",
        f"recording_time: {recorded_at or datetime.now().isoformat()}",
        "source: app_upload",
        f"device_id: {app_id}",
    ]
    if audio_file:
        head.append(f"audio_file: {audio_file}")
    head.append("---")
    # 2026-12-02：落盘前先清车载智驾提示音（与 jobs.py 同口径）
    path.write_text("\n".join(head) + f"\n\n# 记忆 {ts[:8]}\n\n## 原文转录\n{_clean_asr(text).strip()}\n",
                    encoding="utf-8")
    return str(path)


async def _register_and_queue(session: AsyncSession, app, text: str, *,
                              transcript_path: str, duration: int, recorded_at: Optional[str],
                              audio_path: Optional[str]) -> Dict[str, Any]:
    rec = MemoirRecording(
        id=uuid.uuid4().hex,
        pair_id=app.pair_id,
        audio_path=audio_path,
        transcript_path=transcript_path,
        transcript_chars=len(text),
        duration=duration or 0,
        recorded_at=local_dt(recorded_at) or datetime.now(),
        source_type="app",
        status="transcribed",
        note=f"app:{app.id}",
    )
    session.add(rec)
    await session.commit()

    job = None
    if ingest.LLM_ENABLED:
        from .memoir import jobs as jobs_svc
        job = await jobs_svc.enqueue(
            session, app.pair_id, "extract",
            {"recording_ids": [rec.id], "policy": app.llm_lane if app.llm_lane != "auto" else None},
            app_id=app.id, priority=3,
        )
    return {"recording_id": rec.id, "chars": len(text), "job": job,
            "note": None if job else "已入库待抽取（LLM 关闭，未排任务）"}


@router.post("/app/upload/text")
async def app_upload_text(
    body: AppTextIn,
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """APP 直接把（已本地转写的）文本传上来。离线 ASR 场景走这个口。

    kind=style_sample 时不进时间线：只作为文笔训练样本入库，
    适合把以前写的日记/文章搬进来（它们不是"人生事件"，硬抽事件会污染时间线）。
    """
    from .memoir import apps as apps_svc
    app = await _app_from_token(session, x_memoir_token or "")
    if not (body.text or "").strip():
        raise HTTPException(status_code=422, detail="text 不能为空")

    if (body.kind or "memoir") == "style_sample":
        try:
            s = await style_svc.add_sample(
                session, app.pair_id, body.text,
                kind=body.sample_kind or "diary", title=body.title, source="app",
            )
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
        await apps_svc.touch(session, app)
        return {"kind": "style_sample", "sample": s, "recording_id": None,
                "note": "已作为文笔训练样本保存，不进入时间线"}

    path = _write_transcript(app.id, body.text, body.recorded_at)
    await apps_svc.touch(session, app)
    return await _register_and_queue(
        session, app, body.text, transcript_path=path,
        duration=body.duration, recorded_at=body.recorded_at, audio_path=None,
    )


@router.post("/app/upload/chunk")
async def app_upload_chunk(
    file: UploadFile = File(...),
    upload_id: str = Query(...),
    index: int = Query(...),
    total: int = Query(...),
    recorded_at: Optional[str] = Query(None),
    duration: int = Query(0),
    filename: str = Query("audio.wav"),
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """长录音分片上传：每片 ≤1MB，全部到齐自动拼接 + 建记录 + 入队 ASR。

    Cloudflare 隧道扛不住 ≥5MB 的 POST body（实测 502，请求到不了网关），
    整段上传必挂。分片后每片都是小请求，能稳定穿过隧道。
    """
    from .memoir import chunked_upload
    app = await _app_from_token(session, x_memoir_token or "")
    return await chunked_upload.receive_chunk(
        session,
        file=file,
        upload_id=upload_id,
        index=index,
        total=total,
        filename=filename,
        recorded_at=recorded_at,
        duration=duration,
        app_id=app.id,
        pair_id=app.pair_id,
    )


@router.get("/app/upload/chunk/status")
async def app_upload_chunk_status(
    upload_id: str = Query(...),
    total: Optional[int] = Query(None),
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """查某次分片上传的进度：已拼好 / 收到几片 / 该从第几片续传。

    为什么要有（2026-11-26）：57MB 走公网隧道要十几分钟，
    中途断一次就从第 0 片重来的话，这段录音永远传不完。
    APP 重试前先问一次，接着传；已拼好的直接拿 recording_id，不再重复建记录。
    """
    from .memoir import chunked_upload

    await _app_from_token(session, x_memoir_token or "")
    return await chunked_upload.chunk_status(upload_id, total)


@router.post("/app/upload/segment")
async def app_upload_segment(
    file: UploadFile = File(...),
    upload_id: str = Query(...),
    index: int = Query(...),
    final: int = Query(0),
    recorded_at: Optional[str] = Query(None),
    duration: int = Query(0),
    filename: str = Query("seg.aac"),
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """边录边传：口述人停顿 ≥8 秒，APP 把刚说完那一段单独编码成 AAC 送上来。

    和 /app/upload/chunk 的区别（2026-12-06）：
        chunk   = 一段录完的长录音按 256KB 机械切片，全齐才拼 → 20 分钟 150 片，
                  任何一片长期失败整段就永远传不完。
        segment = 按口述的自然停顿切，每段 300~800KB，一次 POST 就完，
                  录音还没结束就已经在传；断了只补那一段。
    final=1 时服务端把该 upload_id 下所有段按序拼成整段，落库 + 入队 ASR。
    """
    from .memoir import segment_upload
    app = await _app_from_token(session, x_memoir_token or "")
    return await segment_upload.receive_segment(
        session,
        file=file,
        upload_id=upload_id,
        index=index,
        final=bool(final),
        filename=filename,
        recorded_at=recorded_at,
        duration=duration,
        app_id=app.id,
        pair_id=app.pair_id,
    )


@router.get("/app/upload/segment/status")
async def app_upload_segment_status(
    upload_id: str = Query(...),
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """这段录音已经收到几段、成品建了没有（APP 续传前先问一句）。"""
    from .memoir import segment_upload
    await _app_from_token(session, x_memoir_token or "")
    return await segment_upload.segment_status(upload_id)


@router.post("/app/upload/audio")
async def app_upload_audio(
    file: UploadFile = File(...),
    recorded_at: Optional[str] = Query(None),
    duration: int = Query(0),
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """APP 上传原始录音：落盘即回 200 + ASR 后台跑（2026-11-21 重构）。

    🔴 为什么不再在请求内同步做 ASR：
        原实现在 HTTP 请求里 await 云端 ASR——30MB 音频要先二次上传阿里云 OSS，
        再串行轮询 3 个 ASR 模型，耗时 60~150 秒。经 Cloudflare 隧道时空闲超时
        先把连接掐断 → 客户端收到 `error code: 502`，后端 access log 还查不到请求。
        上传接口采用「落盘 + create_task 后台 ASR + 立即 200」，
        这里对齐同一架构：本接口只落盘 + 入队 asr 任务，秒回。
        转写/写稿/入库/排抽取由 memoir worker 串行完成，进度可在「采集流水线」看。

        🔴 更正：旧注释关于大文件也能直接传成功的说法是误判——
        网关日志证明所有终端都从没有大文件经公网传到源站，Cloudflare
        对 ≥5MB body 直接 502。长录音请走 /app/upload/chunk 分片接口。
        本接口只适合 ≤1MB 的短录音，保留兼容。
    """
    from .memoir import apps as apps_svc
    app = await _app_from_token(session, x_memoir_token or "")

    raw = await file.read()
    if len(raw) < 100:
        raise HTTPException(status_code=422, detail="音频太小")
    ext = (file.filename or "audio.wav").rsplit(".", 1)[-1].lower()
    if ext not in ("wav", "mp3", "m4a", "aac", "webm", "ogg", "pcm", "opus"):
        ext = "wav"

    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    audio_path = AUDIO_DIR / app.id / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.{ext}"
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(raw)

    # 先建录音记录（status=asr_pending），让 worker 有更新目标、网页能立刻看到
    rec = MemoirRecording(
        id=uuid.uuid4().hex,
        pair_id=app.pair_id,
        audio_path=str(audio_path),
        transcript_path=None,
        transcript_chars=0,
        duration=duration or 0,
        recorded_at=local_dt(recorded_at) or datetime.now(),
        source_type="app",
        status="asr_pending",
        note=f"app:{app.id}",
    )
    session.add(rec)
    await session.commit()
    await apps_svc.touch(session, app)

    # 入队后台 ASR（落库，进程重启不丢）
    from .memoir import jobs as jobs_svc
    rel_audio = str(audio_path.relative_to(APP_ROOT)) if audio_path.is_relative_to(APP_ROOT) else str(audio_path)
    asr_job = await jobs_svc.enqueue(
        session, app.pair_id, "asr",
        {
            "recording_id": rec.id,
            "audio_path": rel_audio,
            "ext": ext,
            "recorded_at": recorded_at,
            "duration": duration,
            "app_id": app.id,
            "lane": app.llm_lane,
        },
        app_id=app.id, priority=2,
    )
    # 兼容 APP：它要求响应里有 recording_id 才算成功，这里给的是真实记录号
    return {
        "recording_id": rec.id,
        "chars": 0,
        "asr_engine": "pending",
        "job": asr_job,
        "note": "已接收，转写在后台进行中（可在采集流水线看进度）",
    }


@router.get("/app/jobs")
async def app_jobs(
    limit: int = Query(20),
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """APP 看自己的处理进度（老人/家属想知道「我昨天说的那段处理好了没」）。"""
    from .memoir import jobs as jobs_svc
    app = await _app_from_token(session, x_memoir_token or "")
    return {"items": await jobs_svc.list_jobs(session, pair_id=app.pair_id, limit=min(limit, 50))}


class AppExtractIn(BaseModel):
    """主动整理：不给 recording_ids 就整理全部还没抽过的转写稿。"""
    recording_ids: Optional[List[str]] = None
    force: bool = False


async def _pending_extract(session: AsyncSession, pair_id: int) -> Dict[str, Any]:
    """哪些录音已经转写好、但还没整理成事件。

    为什么单查 `status=transcribed`：抽取成功会把它推进到 extracted，
    所以这个状态本身就是「待整理」，不需要额外记一张表，天然幂等 ——
    同一个接口连点两下，第二次拿到的就是 0 段。
    """
    base = (
        select(MemoirRecording.id, MemoirRecording.duration, MemoirRecording.recorded_at)
        .where(
            MemoirRecording.pair_id == pair_id,
            or_(MemoirRecording.source_type != "watch_archive",
                MemoirRecording.source_type.is_(None)),
        )
    )
    transcribed = (await session.execute(
        base.where(MemoirRecording.status == "transcribed")
        .order_by(MemoirRecording.recorded_at.asc())
    )).all()
    asr_pending = (await session.execute(
        select(func.count(MemoirRecording.id)).where(
            MemoirRecording.pair_id == pair_id,
            MemoirRecording.status == "asr_pending",
        )
    )).scalar() or 0
    return {
        "transcribed": len(transcribed),
        "asr_pending": int(asr_pending),
        "recording_ids": [r[0] for r in transcribed],
        "minutes": int(sum((r[1] or 0) for r in transcribed) // 60),
        "llm_enabled": bool(ingest.LLM_ENABLED),
    }


@router.get("/app/extract/pending")
async def app_extract_pending(
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """APP 判断要不要显示「现在整理成事件」按钮。

    转写中(asr_pending) 和 待整理(transcribed) 要分开告诉用户：
    前者点了也没用，后者才是真能整理。
    """
    app = await _app_from_token(session, x_memoir_token or "")
    return {"pair_id": app.pair_id, **(await _pending_extract(session, app.pair_id))}


@router.post("/app/extract")
async def app_extract(
    body: AppExtractIn,
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """上传完立刻「主动更新记忆」：把刚转写好的录音排队整理成事件。

    走 enqueue 而不是同步 ingest：LLM 整理一段要几十秒，同步会撞上
    APP 的 30s 读超时，用户看到的是「失败」但后台其实成功了 —— 更糟。
    入队后 APP 轮询 /app/jobs 就能看到进度，跟原有 pipeline 卡片复用同一条链路。
    """
    from .memoir import jobs as jobs_svc
    app = await _app_from_token(session, x_memoir_token or "")
    pend = await _pending_extract(session, app.pair_id)

    if not pend["llm_enabled"]:
        raise HTTPException(
            status_code=409,
            detail="整理功能没打开：需要先允许把口述原文发给云端模型（MEMOIR_LLM_ENABLED=1）",
        )

    ids = [i for i in (body.recording_ids or pend["recording_ids"]) if i]
    # 只接受真的还在「待整理」的 id，避免前端传旧 id 把同一段重复排两遍
    allowed = set(pend["recording_ids"])
    ids = [i for i in ids if i in allowed]
    if not ids:
        return {
            "queued": 0,
            "asr_pending": pend["asr_pending"],
            "note": ("都整理过了，没有新的要整理"
                     if pend["asr_pending"] == 0
                     else f"电脑还在转写 {pend['asr_pending']} 段，转完才能整理"),
        }

    payload: Dict[str, Any] = {"recording_ids": ids}
    if body.force:
        payload["force"] = True
    job = await jobs_svc.enqueue(
        session, app.pair_id, "extract", payload, app_id=app.id, priority=3,
    )
    return {
        "queued": len(ids),
        "job_id": job.get("id"),
        "asr_pending": pend["asr_pending"],
        "note": f"电脑开始整理 {len(ids)} 段，大概 1 分钟",
    }


@router.get("/app/continuation")
async def app_continuation(
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """APP 记录页顶部「上次讲到哪」——口述连续性上下文。

    数据全部来自真实转写稿末尾 + 未确认事件，不编造。
    没有历史时返回 has_last=false，APP 不显示卡片（不报错）。
    """
    from .memoir import continuation as cont_svc
    app = await _app_from_token(session, x_memoir_token or "")
    return await cont_svc.build_continuation(session, app.pair_id)


# ── 采访引导（传记记者 · 2026-12-17）────────────────────────────────────
# 全部走 X-Memoir-Token 反查 pair；状态在书稿目录 interview.json，按账号隔离。

class InterviewDoneIn(BaseModel):
    topic_id: Optional[str] = None


class InterviewDialogueIn(BaseModel):
    role: str = "user"
    text: str = ""


class InterviewTtsIn(BaseModel):
    text: str = ""


@router.get("/app/interview/session")
async def app_interview_session(
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    app = await _app_from_token(session, x_memoir_token or "")
    return await interviewer_svc.get_session(session, app.pair_id)


@router.post("/app/interview/topic/done")
async def app_interview_topic_done(
    body: InterviewDoneIn,
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    app = await _app_from_token(session, x_memoir_token or "")
    return await interviewer_svc.mark_topic_done(session, app.pair_id, body.topic_id)


@router.post("/app/interview/topic/keep")
async def app_interview_topic_keep(
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    app = await _app_from_token(session, x_memoir_token or "")
    return await interviewer_svc.keep_topic(session, app.pair_id)


@router.post("/app/interview/suggestions/refresh")
async def app_interview_refresh(
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    app = await _app_from_token(session, x_memoir_token or "")
    return await interviewer_svc.refresh_suggestions(session, app.pair_id)


@router.post("/app/interview/dialogue")
async def app_interview_dialogue(
    body: InterviewDialogueIn,
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    app = await _app_from_token(session, x_memoir_token or "")
    return await interviewer_svc.add_dialogue(session, app.pair_id, body.role, body.text)


@router.post("/app/interview/tts")
async def app_interview_tts(
    body: InterviewTtsIn,
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    await _app_from_token(session, x_memoir_token or "")
    if not (body.text or "").strip():
        raise HTTPException(status_code=422, detail="text 不能为空")
    return await interviewer_svc.mimo_tts(body.text)


class InterviewAsrIn(BaseModel):
    audio_base64: str = ""
    format: str = "wav"


@router.post("/app/interview/asr_json")
async def app_interview_asr_json(
    body: InterviewAsrIn,
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """实时字幕：APP 传一段 base64 WAV/MP3，走在线 MiMo ASR 秒回文字。"""
    import base64 as _b64
    import time as _time
    await _app_from_token(session, x_memoir_token or "")
    if not body.audio_base64:
        raise HTTPException(status_code=422, detail="audio_base64 不能为空")
    t0 = _time.time()
    try:
        raw = _b64.b64decode(body.audio_base64)
    except Exception:
        raise HTTPException(status_code=422, detail="audio_base64 解码失败")
    mime = "audio/mpeg" if (body.format or "").lower() in ("mp3", "mpeg") else "audio/wav"
    res = await interviewer_svc.mimo_asr(raw, mime)
    res["elapsed_ms"] = int((_time.time() - t0) * 1000)
    return res


@router.post("/app/interview/asr")
async def app_interview_asr(
    file: UploadFile = File(...),
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """实时交互用：分段音频快转（在线 MiMo ASR；后台正式转写仍走本机 ASR）。"""
    await _app_from_token(session, x_memoir_token or "")
    data = await file.read()
    mime = (file.content_type or "audio/wav").lower()
    if (file.filename or "").lower().endswith(".mp3"):
        mime = "audio/mpeg"
    return await interviewer_svc.mimo_asr(data, mime)


# ── APP 核心闭环：内容盘点 + 自传结构定义（2026-11-25）────────────────
#
# 用户明确：录音/上传/事件查看（查说过什么、没说过什么）是 APP 核心功能，
# 要能手机主动触发更新闭环；自传生成要分章分篇、有独立的结构定义环节。
# 全部走 X-Memoir-Token 反查 pair，不信任客户端 pair_id。

@router.get("/app/coverage")
async def app_coverage(
    refresh: bool = Query(False, description="true=主动触发一次待处理任务盘点入队"),
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """APP「已讲 / 没讲完 / 还空着」盘点清单。

    refresh=true 时顺手把处于 asr_pending / transcribed 但未入队进下一步的录音
    补入队（幂等：worker 会跳过已有 job），实现「手机主动触发更新闭环」。
    """
    from .memoir import coverage as cov_svc, jobs as jobs_svc
    app = await _app_from_token(session, x_memoir_token or "")
    triggered = 0
    if refresh:
        # 幂等：已有 queued/running 的 extract job 就不再重复入队（防连点刷屏）。
        # 一次只入一个批量 job，把待抽取录音 id 一起塞进 payload。
        from core.models.db_models import MemoirRecording as MR, MemoirJob as MJ
        from sqlalchemy import select as _select
        pending_ids = set()
        for row in (await session.execute(
            _select(MJ.payload).where(
                MJ.pair_id == app.pair_id,
                MJ.job_type == "extract",
                MJ.status.in_(["queued", "running"]),
            )
        )).all():
            try:
                for rid in (row[0] or {}).get("recording_ids") or []:
                    pending_ids.add(rid)
            except Exception:
                pass
        # 只挑「已转写、尚未抽取成事件」的：status=transcribed，且不在 pending 里
        recs = (await session.execute(
            _select(MR.id).where(
                MR.pair_id == app.pair_id,
                MR.status == "transcribed",
            ).order_by(MR.recorded_at.desc()).limit(20)
        )).scalars().all()
        fresh = [rid for rid in recs if rid not in pending_ids]
        if fresh:
            await jobs_svc.enqueue(
                session, app.pair_id, "extract",
                {"recording_ids": fresh, "force": False}, priority=3,
            )
            triggered = len(fresh)
    data = await cov_svc.build_coverage(session, app.pair_id)
    data["refresh_triggered"] = triggered
    return data


@router.get("/app/outline/suggest")
async def app_outline_suggest(
    order: str = "topic",   # topic=按话题整理 / recorded=按语音录入顺序（2026-12-01）
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """按现有事件生成一份可编辑的自传结构建议（几章几篇、每篇收录哪些事）。不落库。"""
    from .memoir import outline as outline_svc
    app = await _app_from_token(session, x_memoir_token or "")
    return await outline_svc.suggest(session, app.pair_id, order=order)


class OutlineSaveIn(BaseModel):
    outline: Dict[str, Any]
    title: Optional[str] = None
    status: str = "draft"           # draft / confirmed
    note: Optional[str] = None


@router.post("/app/outline/save")
async def app_outline_save(
    body: OutlineSaveIn,
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """保存用户编辑后的结构；version+1，旧版不删。"""
    from .memoir import outline as outline_svc
    app = await _app_from_token(session, x_memoir_token or "")
    if not isinstance(body.outline, dict) or not body.outline.get("chapters"):
        raise HTTPException(status_code=422, detail="大纲至少要有一章")
    return await outline_svc.save(
        session, app.pair_id, outline=body.outline, title=body.title,
        status=body.status, note=body.note,
    )


@router.get("/app/outline/latest")
async def app_outline_latest(
    confirmed_only: bool = Query(False),
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    from .memoir import outline as outline_svc
    app = await _app_from_token(session, x_memoir_token or "")
    row = await outline_svc.latest(session, app.pair_id, confirmed_only=confirmed_only)
    return {"outline": row}


@router.get("/app/outline/versions")
async def app_outline_versions(
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    from .memoir import outline as outline_svc
    app = await _app_from_token(session, x_memoir_token or "")
    return {"items": await outline_svc.list_versions(session, app.pair_id)}


class OutlineGenerateIn(BaseModel):
    outline_id: Optional[str] = None    # 不传则用最新 confirmed 版
    outline: Optional[Dict[str, Any]] = None  # 直接传结构（未保存也能先试生成）
    style: str = "personal"
    use_style: bool = True


@router.post("/app/outline/generate")
async def app_outline_generate(
    body: OutlineGenerateIn,
    x_memoir_token: Optional[str] = Header(None, alias="X-Memoir-Token"),
    session: AsyncSession = Depends(get_session),
):
    """APP「成书」：统一走誊清链 book_sync full（2026-12-14 B3）。

    以前这里入队 outline_book → compose.generate_longform，是事件摘要链，效果和 Demo 差一截。
    现在新用户和 owner 都走同一套：录音原文 → 切场景 → 誊清 → 按 book.json 装配入库；
    book.json 还没有目录时自动按场景顺序挂成第一章初稿。compose 链只留作短篇/试稿。
    body.outline/style 字段保留兼容旧 APP，本接口不再使用。
    """
    from .memoir import bookbuild
    from .memoir import jobs as jobs_svc
    app = await _app_from_token(session, x_memoir_token or "")
    if not ingest.LLM_ENABLED:
        raise HTTPException(status_code=409, detail="成文需要 LLM：设置 MEMOIR_LLM_ENABLED=1 并重启服务")
    bookbuild.ensure_pair_dir(app.pair_id)
    job = await jobs_svc.enqueue(
        session, app.pair_id, "book_sync",
        {"mode": "full"},
        priority=4,
    )
    return {"job": job, "note": "已入队：新录音先切场景、誊清，再装配成书"}


# ── 数据采集流水线：总览 + 维护（第 1 部分）───────────────────────────
#
# 为什么要单独一组接口：网页原来调 /app/jobs 要看任务，但它要求 X-Memoir-Token，
# 调试台 api() 不带这个头 → 401 被吞掉，任务表永远显示「没有任务」。
# 这组接口沿用调试台的 pair_id 约定（与 /recordings、/extract 一致），
# 若请求带 token，middleware 会把 pair_id 强制覆盖成该账号的值，不能跨账号操作。
#
# 8 个阶段里只有 5 个有库表状态；音频落盘 / ASR / 转写稿落盘三个阶段只在文件系统，
# 这里把它们的数量和孤儿文件也扫出来 —— 用户要「展示出来」就要连盲区一起展示。

class PipelineEnqueueIn(BaseModel):
    pair_id: int = 1
    job_type: str = "extract"       # 维护场景只允许 extract / register
    recording_ids: Optional[List[str]] = None
    force: bool = False
    limit: int = 20


@router.get("/pipeline/overview")
async def pipeline_overview(
    pair_id: int = Query(1),
    session: AsyncSession = Depends(get_session),
):
    """数据采集全流程 8 阶段总览：计数、状态、可维护性、异常告警。"""
    from core.models.db_models import (
        MemoirApp, MemoirEvent, MemoirJob, MemoirLlmCall, MemoirPerson, MemoirPlace,
    )
    from .memoir import worker as worker_svc

    pair_id = _require_pair(pair_id)
    app_ids = [r[0] for r in (await session.execute(
        select(MemoirApp.id).where(MemoirApp.pair_id == pair_id)
    )).all()]

    def _files(root: Path, pattern: str = "*") -> List[Path]:
        out: List[Path] = []
        for aid in app_ids:
            d = root / aid
            if d.exists():
                out.extend(f for f in d.rglob(pattern) if f.is_file())
        return out

    audio_files = _files(AUDIO_DIR)
    transcript_files = _files(TRANSCRIPT_DIR, "*.md")

    def _group_counts(rows) -> Dict[str, int]:
        return {str(k): int(v or 0) for k, v in rows}

    rec_counts = _group_counts((await session.execute(
        select(MemoirRecording.status, func.count())
        .where(MemoirRecording.pair_id == pair_id)
        .group_by(MemoirRecording.status)
    )).all())
    job_counts = _group_counts((await session.execute(
        select(MemoirJob.status, func.count())
        .where(MemoirJob.pair_id == pair_id)
        .group_by(MemoirJob.status)
    )).all())
    event_counts = _group_counts((await session.execute(
        select(MemoirEvent.status, func.count())
        .where(MemoirEvent.pair_id == pair_id)
        .group_by(MemoirEvent.status)
    )).all())
    llm_ok = llm_fail = 0
    for ok, n in (await session.execute(
        select(MemoirLlmCall.ok, func.count())
        .where(MemoirLlmCall.pair_id == pair_id)
        .group_by(MemoirLlmCall.ok)
    )).all():
        if ok:
            llm_ok += int(n or 0)
        else:
            llm_fail += int(n or 0)

    people_n = int((await session.execute(
        select(func.count()).select_from(MemoirPerson)
        .where(MemoirPerson.pair_id == pair_id)
    )).scalar() or 0)
    places_n = int((await session.execute(
        select(func.count()).select_from(MemoirPlace)
        .where(MemoirPlace.pair_id == pair_id)
    )).scalar() or 0)

    # running 超过 1 小时视为卡死（worker 没有 watchdog，进程硬杀后任务会永远 running）
    stuck_n = int((await session.execute(
        select(func.count()).select_from(MemoirJob)
        .where(MemoirJob.pair_id == pair_id,
               MemoirJob.status == "running",
               MemoirJob.started_at < datetime.utcnow() - timedelta(hours=1))
    )).scalar() or 0)

    # 孤儿音频：落了盘但没有任何 recording 引用（ASR 全失败时会产生）
    referenced = set()
    for p in (await session.execute(
        select(MemoirRecording.audio_path).where(MemoirRecording.pair_id == pair_id)
    )).all():
        if p[0]:
            referenced.add(Path(str(p[0])).name)
    orphan_audio = sum(1 for f in audio_files if f.name not in referenced)

    rec_total = sum(int(v or 0) for v in rec_counts.values())
    job_total = sum(int(v or 0) for v in job_counts.values())
    event_total = sum(int(v or 0) for v in event_counts.values())

    def stage(key, label, count, maintainable, state, detail):
        return {"key": key, "label": label, "count": int(count),
                "maintainable": maintainable, "state": state, "detail": detail}

    stages = [
        stage("audio", "① 音频落盘", len(audio_files), False,
              "warn" if orphan_audio else ("ok" if audio_files else "empty"),
              f"孤儿文件 {orphan_audio} 个（ASR 失败会留下无记录音频）"),
        stage("asr", "② ASR 转写", rec_total, False, "ok" if rec_total else "empty",
              "云端优先 → whisper 兜底；无独立状态字段，成功数=录音记录数"),
        stage("transcript", "③ 转写稿落盘", len(transcript_files), False,
              "ok" if transcript_files else "empty", "Markdown 转写稿，读不到就是文件丢了"),
        stage("recording", "④ 录音入库", rec_total, True,
              "ok" if rec_total else "empty",
              f"transcribed {int(rec_counts.get('transcribed', 0))} · extracted {int(rec_counts.get('extracted', 0))}"),
        stage("job", "⑤ 抽取任务", job_total, True,
              "warn" if (job_counts.get("failed") or stuck_n) else ("ok" if job_total else "empty"),
              f"queued {int(job_counts.get('queued',0))} · running {int(job_counts.get('running',0))} · "
              f"done {int(job_counts.get('done',0))} · failed {int(job_counts.get('failed',0))}；卡死 {stuck_n}"),
        stage("llm", "⑥ LLM 抽取", llm_ok + llm_fail, False,
              "warn" if llm_fail else ("ok" if (llm_ok + llm_fail) else "empty"),
              f"成功 {llm_ok} · 失败 {llm_fail}（本地/云端双通道留痕）"),
        stage("events", "⑦ 抽取产物", event_total, True,
              "ok" if event_total else "empty",
              f"事件 {event_total} · 人物 {people_n} · 地点 {places_n}；待确认 {int(event_counts.get('pending',0))}"),
        stage("review", "⑧ 人工复核", int(event_counts.get("confirmed", 0)), True,
              "warn" if event_counts.get("pending") else ("ok" if event_total else "empty"),
              f"已确认 {int(event_counts.get('confirmed',0))} · 待确认 {int(event_counts.get('pending',0))} · "
              f"存疑 {int(event_counts.get('conflict',0))}"),
    ]

    alerts = []
    if orphan_audio:
        alerts.append(f"{orphan_audio} 个音频已落盘但没入库，多半是 ASR 失败，需人工处理")
    if stuck_n:
        alerts.append(f"{stuck_n} 个任务卡在 running 超过 1 小时，worker 重启也不会捡起")
    if job_counts.get("failed"):
        alerts.append(f"{job_counts['failed']} 个任务失败，可在任务表点重试")
    if llm_fail:
        alerts.append(f"LLM 调用失败 {llm_fail} 次，去「设置中心」看双通道状态")

    return {
        "pair_id": pair_id,
        "stages": stages,
        "worker": worker_svc.status(),
        "alerts": alerts,
        "orphan_audio": orphan_audio,
        "stuck_jobs": stuck_n,
        "job_counts": {k: int(v or 0) for k, v in job_counts.items()},
        "event_counts": {k: int(v or 0) for k, v in event_counts.items()},
    }


@router.get("/pipeline/jobs")
async def pipeline_jobs(
    pair_id: int = Query(1),
    status: Optional[str] = None,
    limit: int = Query(50),
    session: AsyncSession = Depends(get_session),
):
    """任务队列（调试台可读）。失败原因在 error / result.results[].error。"""
    from .memoir import jobs as jobs_svc
    pair_id = _require_pair(pair_id)
    return {"items": await jobs_svc.list_jobs(
        session, pair_id=pair_id, status=status, limit=min(limit, 200)
    )}


def _owned_job(session_result_job: Dict[str, Any], pair_id: int) -> bool:
    return bool(session_result_job) and session_result_job.get("pair_id") == pair_id


@router.post("/pipeline/jobs/{job_id}/retry")
async def pipeline_retry_job(
    job_id: str,
    pair_id: int = Query(1),
    session: AsyncSession = Depends(get_session),
):
    """重试失败/已取消的任务；只能操作自己 pair 的任务。"""
    from .memoir import jobs as jobs_svc
    pair_id = _require_pair(pair_id)
    row = await jobs_svc.get_job(session, job_id)
    if not _owned_job(row, pair_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    try:
        return await jobs_svc.retry(session, job_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.post("/pipeline/jobs/{job_id}/cancel")
async def pipeline_cancel_job(
    job_id: str,
    pair_id: int = Query(1),
    session: AsyncSession = Depends(get_session),
):
    """取消排队中的任务（running 不可取消）。"""
    from .memoir import jobs as jobs_svc
    pair_id = _require_pair(pair_id)
    row = await jobs_svc.get_job(session, job_id)
    if not _owned_job(row, pair_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    try:
        return await jobs_svc.cancel(session, job_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.post("/pipeline/enqueue")
async def pipeline_enqueue(body: PipelineEnqueueIn,
                           session: AsyncSession = Depends(get_session)):
    """手动补入队：LLM 关闭时留下的 transcribed 录音、重跑一段都靠它。"""
    from .memoir import jobs as jobs_svc
    pair_id = _require_pair(body.pair_id)
    if body.job_type not in ("extract", "register"):
        raise HTTPException(status_code=422, detail="维护只允许补 extract / register 任务")
    payload: Dict[str, Any] = {"limit": body.limit}
    if body.recording_ids:
        payload["recording_ids"] = body.recording_ids
    if body.force:
        payload["force"] = True
    try:
        return await jobs_svc.enqueue(
            session, pair_id, body.job_type, payload, priority=3,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
