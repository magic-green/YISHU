"""后台任务队列（落库 + 单 worker 串行执行）

为什么队列要落库：
    一批转写稿抽取要几分钟到几十分钟，服务重启/崩溃不能把任务丢掉；
    后台也要能回答「这条任务为什么失败、卡在哪一步」。

为什么只跑 1 个任务：
    本机 6GB 显存，Ollama 本地 7b 占 2.8GB、embedding 再占一点，
    并发只会互相挤爆（这是踩过的坑，不是保守）。

任务类型：
    register       扫描转写稿 → memoir_recordings
    extract        转写稿 → 事件/人物/地点（需要 LLM 开关）
    compose        分章成文（需要 LLM 开关）
    full_assemble  各章拼全本（纯装配，不调模型）
    mirror         导出 JSON 镜像
    export_docs    把生成稿导出成 md 文件
"""
import glob
import os
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import MemoirApp, MemoirDoc, MemoirJob, MemoirRecording

from . import compose, export, ingest, noise, style as style_svc
from .transcript_clean import clean_text as _clean_asr

JOB_TYPES = ("asr", "register", "extract", "compose", "compose_book", "outline_book", "full_assemble", "mirror", "export_docs", "style", "book_sync", "book_rewrite")

# 2026-12-20 owner 口径：后台转写完成、单段录音转写超过这个字数就自动排一次 extract；
# 不足 500 字的短录音不自动抽（减少碎片事件/模型调用），仍可由「更新记忆」手动触发。
AUTO_EXTRACT_MIN_CHARS = int(os.getenv("MEMOIR_AUTO_EXTRACT_MIN_CHARS", "500"))
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
WATCH_TRANSCRIPTS = os.path.join(PROJECT_ROOT, "data", "watch_transcripts")


def job_brief(j: MemoirJob) -> Dict[str, Any]:
    return {
        "id": j.id,
        "pair_id": j.pair_id,
        "app_id": j.app_id,
        "job_type": j.job_type,
        "status": j.status,
        "priority": j.priority,
        "attempts": j.attempts,
        "max_attempts": j.max_attempts,
        "progress": j.progress,
        "payload": j.payload or {},
        "result": j.result,
        "error": j.error,
        "started_at": j.started_at.isoformat() if j.started_at else None,
        "finished_at": j.finished_at.isoformat() if j.finished_at else None,
        "created_at": j.created_at.isoformat() if j.created_at else None,
    }


# ── 入队 / 查询 ──────────────────────────────────────────────────────────

async def enqueue(
    session: AsyncSession,
    pair_id: int,
    job_type: str,
    payload: Optional[Dict[str, Any]] = None,
    *,
    app_id: Optional[str] = None,
    priority: int = 5,
    max_attempts: int = 2,
) -> Dict[str, Any]:
    if job_type not in JOB_TYPES:
        raise ValueError(f"job_type 必须是 {JOB_TYPES} 之一")
    job = MemoirJob(
        id=uuid.uuid4().hex,
        pair_id=pair_id,
        app_id=app_id,
        job_type=job_type,
        payload=payload or {},
        priority=priority,
        max_attempts=max_attempts,
    )
    session.add(job)
    await session.commit()
    return job_brief(job)


async def list_jobs(
    session: AsyncSession,
    *,
    pair_id: Optional[int] = None,
    status: Optional[str] = None,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    q = select(MemoirJob)
    if pair_id:
        q = q.where(MemoirJob.pair_id == pair_id)
    if status:
        q = q.where(MemoirJob.status == status)
    q = q.order_by(MemoirJob.created_at.desc()).limit(limit)
    return [job_brief(j) for j in (await session.execute(q)).scalars().all()]


async def get_job(session: AsyncSession, job_id: str) -> Optional[Dict[str, Any]]:
    j = (await session.execute(select(MemoirJob).where(MemoirJob.id == job_id))).scalar_one_or_none()
    return job_brief(j) if j else None


async def cancel(session: AsyncSession, job_id: str) -> Dict[str, Any]:
    j = (await session.execute(select(MemoirJob).where(MemoirJob.id == job_id))).scalar_one_or_none()
    if not j:
        raise ValueError("任务不存在")
    if j.status == "running":
        raise ValueError("任务正在执行，无法取消（等它跑完）")
    j.status = "canceled"
    j.finished_at = datetime.utcnow()
    await session.commit()
    return job_brief(j)


async def retry(session: AsyncSession, job_id: str) -> Dict[str, Any]:
    j = (await session.execute(select(MemoirJob).where(MemoirJob.id == job_id))).scalar_one_or_none()
    if not j:
        raise ValueError("任务不存在")
    if j.status not in ("failed", "canceled"):
        raise ValueError("只有失败/已取消的任务可以重试")
    j.status = "queued"
    j.attempts = 0
    j.error = None
    j.started_at = None
    j.finished_at = None
    await session.commit()
    return job_brief(j)


_last_claimed_pair: Optional[int] = None


async def claim_next(session: AsyncSession) -> Optional[MemoirJob]:
    """取一条最高优先级的 queued 任务并置为 running。

    多账号公平（2026-12-20）：同优先级下如果队列里还有其他账号的任务，
    优先轮换到别的账号，避免一个账号一次塞很多 extract/compose 把其他人堵在后面。
    """
    global _last_claimed_pair
    rows = (await session.execute(
        select(MemoirJob).where(MemoirJob.status == "queued")
        .order_by(MemoirJob.priority, MemoirJob.created_at).limit(50)
    )).scalars().all()
    if not rows:
        return None
    j = rows[0]
    same_prio = [x for x in rows if x.priority == j.priority]
    if _last_claimed_pair is not None and j.pair_id == _last_claimed_pair:
        alt = next((x for x in same_prio if x.pair_id != _last_claimed_pair), None)
        if alt is not None:
            j = alt
    j.status = "running"
    j.started_at = datetime.utcnow()
    j.attempts += 1
    _last_claimed_pair = j.pair_id
    await session.commit()
    return j


# ── 执行 ─────────────────────────────────────────────────────────────────

async def run_job(session: AsyncSession, job: MemoirJob) -> Dict[str, Any]:
    """执行一条任务。异常向上抛，由 worker 决定重试还是失败。"""
    payload = job.payload or {}
    handler = {
        "asr": _do_asr,
        "register": _do_register,
        "extract": _do_extract,
        "compose": _do_compose,
        "compose_book": _do_compose_book,
        "outline_book": _do_outline_book,
        "full_assemble": _do_full_assemble,
        "mirror": _do_mirror,
        "export_docs": _do_export_docs,
        "style": _do_style,
        "book_sync": _do_book_sync,
        "book_rewrite": _do_book_rewrite,
    }.get(job.job_type)
    if not handler:
        raise ValueError(f"未知任务类型 {job.job_type}")
    # 2026-12-14 B1：任务按自己的 pair 读写 _book（worker 串行，套完即复原）
    from . import bookbuild
    with bookbuild.pair_scope(job.pair_id):
        return await handler(session, job, payload)


async def _set_progress(session: AsyncSession, job: MemoirJob, pct: int) -> None:
    job.progress = max(0, min(100, int(pct)))
    await session.commit()


async def _do_register(session, job: MemoirJob, payload: Dict[str, Any]) -> Dict[str, Any]:
    """登记转写稿。payload: {glob?|paths?, source_type?, include_archive?}"""
    paths: List[str] = list(payload.get("paths") or [])
    pattern = payload.get("glob") or os.path.join(WATCH_TRANSCRIPTS, "*.md")
    if not paths:
        paths = sorted(glob.glob(pattern))
    if payload.get("limit"):
        paths = paths[: int(payload["limit"])]

    existing = {r[0] for r in (await session.execute(
        select(MemoirRecording.transcript_path).where(MemoirRecording.pair_id == job.pair_id)
    )).all()}

    added = skipped_archive = dup = 0
    for i, path in enumerate(paths):
        if path in existing:
            dup += 1
            continue
        meta, body = ingest.read_transcript(path)
        if not body:
            continue
        if meta.get("_is_archive") and not payload.get("include_archive"):
            skipped_archive += 1
            continue
        session.add(MemoirRecording(
            id=uuid.uuid4().hex,
            pair_id=job.pair_id,
            audio_path=meta.get("audio_file"),
            transcript_path=path,
            transcript_chars=len(body),
            recorded_at=_parse_dt(meta.get("recording_time")),
            source_type=payload.get("source_type") or ("watch" if meta.get("source") else "manual"),
            status="transcribed",
            note=meta.get("device_id"),
        ))
        added += 1
        if i % 20 == 0:
            await _set_progress(session, job, i * 100 / max(1, len(paths)))
    await session.commit()
    return {"scanned": len(paths), "added": added, "duplicate": dup,
            "skipped_archive": skipped_archive}


async def _auto_enqueue_extract(session: AsyncSession, job: MemoirJob,
                                rec: MemoirRecording, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """单段录音转写完成且字数超过阈值时，自动排一次 extract（同一段去重）。"""
    if rec.status != "transcribed":
        return None
    if int(rec.transcript_chars or 0) < AUTO_EXTRACT_MIN_CHARS:
        return None
    if not ingest.LLM_ENABLED:
        return None
    live = (await session.execute(
        select(MemoirJob.id).where(
            MemoirJob.pair_id == rec.pair_id,
            MemoirJob.job_type == "extract",
            MemoirJob.status.in_(("queued", "running")),
            cast(MemoirJob.payload, String).like(f"%{rec.id}%"),
        ).limit(1)
    )).first()
    if live:
        return {"id": live[0], "deduped": True}
    lane = payload.get("lane")
    policy = payload.get("policy") or (lane if lane not in (None, "", "auto") else None)
    return await enqueue(
        session, rec.pair_id, "extract",
        {"recording_ids": [rec.id], "policy": policy},
        app_id=job.app_id or payload.get("app_id"),
        priority=3,
    )


async def _do_asr(session, job: MemoirJob, payload: Dict[str, Any]) -> Dict[str, Any]:
    """APP 上传后的后台转写。payload: {recording_id, audio_path, ext, recorded_at, duration, app_id, lane}

    为什么要单独一个后台任务（2026-11-21）：
        APP 上传接口原来在请求内同步跑云端 ASR（30MB 音频要二次上传 OSS + 3 模型轮询），
        耗时 60~150 秒。经公网网关时 Cloudflare 空闲超时先把连接掐断 → 502，
        且后端 access log 无记录。上传接口采用「落盘即回 200 + ASR 后台跑」，
        所以 33.8MB 也能传成功。这里把忆述对齐同一架构：上传秒回，转写交给本 worker。
    """
    from pathlib import Path
    from datetime import datetime as _dt
    import uuid as _uuid
    from core.models.db_models import MemoirRecording

    rid = payload.get("recording_id")
    audio_rel = payload.get("audio_path")
    ext = (payload.get("ext") or "wav").lower()
    if not rid or not audio_rel:
        raise ValueError("asr 任务缺少 recording_id / audio_path")

    # audio_path 存的是相对项目根的字符串，还原成绝对路径
    f = Path(audio_rel)
    if not f.is_absolute():
        f = Path(PROJECT_ROOT) / f
    if not f.exists():
        raise FileNotFoundError(f"音频文件不存在：{f}")
    raw = f.read_bytes()

    # 2026-12-20 owner 口径：后台转写本机 whisper 优先、云端兜底（在线 API 只服务实时交互字幕）；
    # 本机失败（模型不可用/异常）再走云端，既省云端费用又减少原声外发。
    from capabilities.adapters.perception import ASRAdapter, CloudASRAdapter
    text, engine = "", "none"
    for name, adapter in (("whisper", ASRAdapter()), ("cloud", CloudASRAdapter())):
        try:
            if name == "cloud":
                r = await adapter.transcribe_bytes(raw, language="zh", audio_format=ext)
            else:
                r = await adapter.transcribe_bytes(raw, language="zh")
            t = (r or {}).get("text") or ""
            if t.strip():
                text, engine = t, name
                break
        except Exception as e:
            print(f"[MemoirWorker] asr {name} 失败：{type(e).__name__}: {e}")
            continue
    if not text.strip():
        raise RuntimeError("ASR 没有识别出内容（音频可能是空的/纯噪声）")

    # 写转写稿（格式与原 router_memoir._write_transcript 一致，保证 read_transcript 能读回）
    transcript_dir = Path(PROJECT_ROOT) / "data" / "02_preprocess_cache" / "asr_temp"
    transcript_dir.mkdir(parents=True, exist_ok=True)
    ts = _dt.now().strftime("%Y%m%d_%H%M%S")
    app_id = payload.get("app_id") or "app"
    tp = transcript_dir / app_id / f"app_{ts}_{_uuid.uuid4().hex[:8]}.md"
    tp.parent.mkdir(parents=True, exist_ok=True)
    recorded_at = payload.get("recorded_at") or _dt.utcnow().isoformat()
    head = ["---", f"recording_time: {recorded_at}", "source: app_upload",
            f"device_id: {app_id}", f"audio_file: {f.name}", "---"]
    # 2026-12-02：落盘前先清车载智驾提示音。owner 常边开车边录音，
    # 车机的「您正在控制方向，请注意接管」会被 ASR 当成他的话混进原文，
    # 7 篇 171 字，还有劈进句子中间的。清在这里，后面所有链路都干净。
    tp.write_text("\n".join(head) + f"\n\n# 记忆 {ts[:8]}\n\n## 原文转录\n{_clean_asr(text).strip()}\n",
                  encoding="utf-8")

    # 更新录音记录：转写完成
    rec = (await session.execute(
        select(MemoirRecording).where(MemoirRecording.id == rid)
    )).scalar_one_or_none()
    if rec is None:
        raise RuntimeError(f"找不到录音记录 {rid}")
    rec.transcript_path = str(tp)
    rec.transcript_chars = len(text)
    # B9：噪声录音自动标 ignored（只改状态，不删稿），不进抽取/待确认/成书
    noise_reason = noise.classify(_clean_asr(text))
    rec.status = "ignored" if noise_reason else "transcribed"
    await session.commit()

    # 2026-12-20：转写完成且本段转写 > 500 字 → 自动排一次内容提取（按录音段去重）；
    # 不足 500 字的短段不自动抽，仍可由 APP「更新记忆」手动触发。
    auto_job = await _auto_enqueue_extract(session, job, rec, payload)
    return {"recording_id": rid, "chars": len(text), "asr_engine": engine,
            "transcript_path": str(tp), "ignored": bool(noise_reason),
            "ignored_reason": noise_reason,
            "auto_extract": bool(auto_job), "auto_extract_job": auto_job}


async def _do_extract(session, job: MemoirJob, payload: Dict[str, Any]) -> Dict[str, Any]:
    """抽取入库。payload: {recording_ids?|limit?, force?, policy?, allow_archive?}"""
    ids = payload.get("recording_ids")
    if not ids:
        limit = int(payload.get("limit") or 20)
        ids = [r[0] for r in (await session.execute(
            select(MemoirRecording.id).where(
                MemoirRecording.pair_id == job.pair_id,
                MemoirRecording.status == "transcribed",
            ).order_by(MemoirRecording.recorded_at).limit(limit)
        )).all()]
    if not ids:
        return {"processed": 0, "note": "没有待抽取的录音"}

    results = []
    created = 0
    errors = []
    for i, rid in enumerate(ids):
        try:
            r = await ingest.ingest_recording(
                session, job.pair_id, rid,
                force=bool(payload.get("force")),
                allow_archive=bool(payload.get("allow_archive")),
                job_id=job.id, policy=payload.get("policy"),
            )
            created += int(r.get("created") or 0)
            if r.get("error"):
                errors.append(f"{rid[:8]}: {r['error']}")
        except Exception as e:
            r = {"recording_id": rid, "error": f"{type(e).__name__}: {e}"}
            errors.append(f"{rid[:8]}: {type(e).__name__}: {e}")
        results.append(r)
        await _set_progress(session, job, (i + 1) * 100 / len(ids))

    # 🔴 2026-12-01：全都失败时不能返回「done」了事 —— 手机上看到的是无限转圈后什么都没有。
    # 抛出去让 worker 记 error、按 attempts 重试，最终 failed 带原因，APP 才有话可说。
    if errors and created == 0:
        raise RuntimeError("；".join(errors)[:800])

    out = {"processed": len(results), "created": created, "results": results}
    if errors:
        out["errors"] = errors
    return out


async def _do_compose(session, job: MemoirJob, payload: Dict[str, Any]) -> Dict[str, Any]:
    wc = payload.get("word_count")
    return await compose.generate_chapter(
        session, job.pair_id,
        chapter=payload.get("chapter"),
        event_ids=payload.get("event_ids"),
        title=payload.get("title"),
        style=payload.get("style") or "elegant",
        # 不传字数就别硬塞 800——细节保全模式会按素材量自动定
        word_count=int(wc) if wc else None,
        policy=payload.get("policy"),
        job_id=job.id,
        use_style=bool(payload.get("use_style", True)),
        detail_level=payload.get("detail_level") or "full",
    )


async def _do_compose_book(session, job: MemoirJob, payload: Dict[str, Any]) -> Dict[str, Any]:
    """整本长篇生成（万字级）。payload: {chapter?, event_ids?, title?, style?, use_style?}

    为什么单独一个任务类型而不是走同步接口：
      写完一本要跑几段到几十段模型调用（几分钟），同步 HTTP 会被 Cloudflare 空闲超时掐断
      （和上传 502 是同一个坑）。所以入队 + 轮询 job 进度，进度按段回写。
    """
    async def _progress(pct: int) -> None:
        await _set_progress(session, job, pct)

    return await compose.generate_longform(
        session, job.pair_id,
        chapter=payload.get("chapter"),
        event_ids=payload.get("event_ids"),
        title=payload.get("title"),
        style=payload.get("style") or "spoken",
        policy=payload.get("policy"),
        job_id=job.id,
        use_style=bool(payload.get("use_style", True)),
        progress_cb=_progress,
    )


async def _do_outline_book(session, job: MemoirJob, payload: Dict[str, Any]) -> Dict[str, Any]:
    """按可编辑大纲逐篇生成整本自传（2026-11-25）。

    payload: {outline_id?, outline?, style?, use_style?}
    大纲已由用户在 APP 上确认，这里不再自动改结构，只负责逐篇写。
    每写完一篇回写进度（篇数百分比），任一篇失败则该 job 失败、已完成篇保留。
    """
    from . import outline as outline_svc

    outline_id = payload.get("outline_id")
    outline_obj = payload.get("outline")
    if outline_id and not outline_obj:
        row = await outline_svc.get(session, job.pair_id, outline_id)
        outline_obj = (row or {}).get("outline")

    if not outline_obj:
        # 没传大纲就退回最新确认版
        row = await outline_svc.latest(session, job.pair_id, confirmed_only=True)
        outline_obj = (row or {}).get("outline")
    if not outline_obj:
        raise ValueError("没有可用的自传结构，请先在 APP 上定义并保存大纲")

    pieces = list(outline_svc.iter_pieces(outline_obj))
    if not pieces:
        raise ValueError("大纲里没有任何可生成的篇")

    total = len(pieces)
    done: List[Dict[str, Any]] = []
    for idx, (chapter_title, piece_title, event_ids, word_count) in enumerate(pieces, 1):
        await _set_progress(session, job, int((idx - 1) * 100 / total))
        title = f"{chapter_title}·{piece_title}" if chapter_title else piece_title
        try:
            result = await compose.generate_longform(
                session, job.pair_id,
                event_ids=event_ids,
                title=title,
                chapter=chapter_title or None,
                style=payload.get("style") or "spoken",
                job_id=job.id,
                use_style=bool(payload.get("use_style", True)),
            )
            done.append({"title": title, "doc_id": result.get("doc_id"),
                         "word_count": result.get("word_count") or 0})
        except Exception as e:
            # 已完成篇保留；失败篇+剩余篇记下来，方便用户接着补
            return {
                "outline_id": outline_id,
                "done": done,
                "failed": {"title": title, "error": str(e)},
                "remaining": total - idx,
                "total": total,
                "note": f"已写完 {len(done)}/{total} 篇，其余可在结构页重新生成",
            }
    await _set_progress(session, job, 100)
    return {
        "outline_id": outline_id,
        "done": done,
        "total": total,
        "note": f"按结构写完全部 {total} 篇",
    }


async def _do_style(session, job: MemoirJob, payload: Dict[str, Any]) -> Dict[str, Any]:
    """文笔画像蒸馏。payload: {policy?, scope?}"""
    return await style_svc.distill(
        session, job.pair_id, policy=payload.get("policy"), job_id=job.id,
        scope=payload.get("scope") or "both",
    )


async def _do_full_assemble(session, job: MemoirJob, payload: Dict[str, Any]) -> Dict[str, Any]:
    return await compose.assemble_full(session, job.pair_id,
                                       title=payload.get("title") or "我的回忆录")


async def _do_book_sync(session, job: MemoirJob, payload: Dict[str, Any]) -> Dict[str, Any]:
    """按 _book/book.json 装配成书入库。payload: {mode: "render"|"full", title?}

    为什么入队而不是同步返回：full 模式要先给新录音切场景、再逐段誊清，
    十几段就是几分钟，同步 HTTP 会被 Cloudflare 空闲超时掐掉（和上传 502 同一个坑）。
    render 模式虽然秒级，也走同一个任务类型，前端只认一种轮询。
    """
    from . import bookbuild

    async def _p(pct: int, msg: str = "") -> None:
        await _set_progress(session, job, pct)

    return await bookbuild.build(
        session, job.pair_id,
        mode=(payload.get("mode") or "full"),
        title=payload.get("title") or None,
        on_progress=_p)


async def _do_book_rewrite(session, job: MemoirJob, payload: Dict[str, Any]) -> Dict[str, Any]:
    """按当前 book.json 结构逐节重写。payload: {style?}

    整本重写 generate_longform() 不读结构、提示词禁标题，交出来是平铺长文；
    这条保留 ##/###/####，只重写节正文，最后仍走 save_text() 入库成新版本。
    """
    from . import rewrite

    async def _p(pct: int) -> None:
        await _set_progress(session, job, pct)

    return await rewrite.rewrite_by_structure(
        session, job.pair_id,
        style=payload.get("style") or "written",
        job_id=job.id,
        progress_cb=_p,
    )


async def _do_mirror(session, job: MemoirJob, payload: Dict[str, Any]) -> Dict[str, Any]:
    return await export.export_events_mirror(session, job.pair_id)


async def _do_export_docs(session, job: MemoirJob, payload: Dict[str, Any]) -> Dict[str, Any]:
    docs = (await session.execute(
        select(MemoirDoc).where(MemoirDoc.pair_id == job.pair_id)
    )).scalars().all()
    out = []
    for d in docs:
        path = export.export_doc({
            "title": d.title, "version": d.version, "content": d.content
        })
        d.content_path = path
        out.append({"doc_id": d.id, "path": path})
    await session.commit()
    return {"exported": len(out), "files": out}


def _parse_dt(s):
    if not s:
        return None
    v = str(s).strip().replace("Z", "")
    try:
        return datetime.fromisoformat(v)
    except Exception:
        return None
