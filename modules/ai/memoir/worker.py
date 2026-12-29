"""后台 worker · 串行消费 memoir_jobs

启动：core/main.py 的 lifespan 里 start()，关闭时 stop()。
默认开启（MEMOIR_WORKER_ENABLED=1）；关掉后任务只入队不执行，方便调试。

设计取舍：
- **单 worker 串行**：本机 6GB 显存，本地 7b 模型一并发就互相挤爆。
- **任务落库 + 每步 commit**：进程崩了任务还在，重启继续跑。
- **失败重试**：attempts < max_attempts 回 queued，否则 failed 并留 error 原文。
- 缺表时不刷屏：识别 "no such table" 后退避 60s，只警告一次。
"""
import asyncio
import json
import os
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import AsyncSessionLocal
from core.models.db_models import MemoirJob, MemoirRecording

from . import jobs

ENABLED = os.getenv("MEMOIR_WORKER_ENABLED", "1") == "1"
POLL_SECONDS = float(os.getenv("MEMOIR_WORKER_POLL", "3"))
_IDLE_SLEEP = POLL_SECONDS
_MISSING_TABLE_SLEEP = 60.0

# 自愈：每 N 次空闲检查一回「状态说该干、队列里却没任务」的死记录
_HEAL_EVERY_IDLE = max(1, int(20 / max(POLL_SECONDS, 1)))   # 约 60 秒一次
_HEAL_BATCH = 3
# 音频滚动清理（7 天 / 30 条）不必每次都跑：每 60 次自愈 ≈ 1 小时跑一次
_GC_EVERY_HEALS = 60

_task: Optional[asyncio.Task] = None
_warned_missing_table = False
_last_error: Optional[str] = None
_processed = 0
_idle_rounds = 0
_healed_total = 0
_heal_count = 0


def _jsonable(obj: Any) -> Any:
    try:
        return json.loads(json.dumps(obj, ensure_ascii=False, default=str))
    except Exception:
        return {"repr": str(obj)[:2000]}


async def _run_one(session: AsyncSession, job: MemoirJob) -> None:
    job_id = job.id
    try:
        result = await jobs.run_job(session, job)
        job.status = "done"
        job.progress = 100
        job.result = _jsonable(result)
        job.finished_at = datetime.utcnow()
        job.error = None
        await session.commit()
    except Exception as e:
        global _last_error
        _last_error = f"{job.job_type}: {type(e).__name__}: {e}"
        print(f"[MemoirWorker] job {job_id[:8]} 失败：{_last_error}")
        # 丢弃半成品写入，然后重新取一行来改状态（rollback 后对象已过期）
        try:
            await session.rollback()
        except Exception:
            pass
        row = (await session.execute(
            select(MemoirJob).where(MemoirJob.id == job_id)
        )).scalar_one_or_none()
        if row is None:
            return
        row.error = _last_error[:2000]
        if row.attempts >= row.max_attempts:
            row.status = "failed"
            row.finished_at = datetime.utcnow()
        else:
            row.status = "queued"          # 留给下一次重试
        await session.commit()


async def _loop() -> None:
    global _warned_missing_table, _processed, _idle_rounds, _healed_total, _heal_count
    while True:
        try:
            async with AsyncSessionLocal() as session:
                job = await jobs.claim_next(session)
                if job is None:
                    # 队列空了才有空做一次体检 —— 有人排队时别抢着改数据
                    _idle_rounds += 1
                    if _idle_rounds % _HEAL_EVERY_IDLE == 0:
                        try:
                            n = await _heal(session)
                            if n:
                                _healed_total += n
                                print(f"[MemoirWorker] 自愈补排 {n} 条（累计 {_healed_total}）")
                            _heal_count += 1
                            # 音频只是「上传 → 转写」的载体，转写完就不用留：
                            # 只保留最近 7 天 / 30 条的窗口，其余删掉腾空间
                            if _heal_count % _GC_EVERY_HEALS == 0:
                                from . import audio_gc
                                g = await audio_gc.gc(session, dry_run=False)
                                if g["deleted"]:
                                    print(f"[MemoirWorker] 音频滚动清理 {g['deleted']} 条，"
                                          f"释放 {g['freed_mb']}MB（窗口 {g['window']}）")
                        except Exception as he:
                            print(f"[MemoirWorker] 自愈跳过：{type(he).__name__}: {he}")
                    await asyncio.sleep(_IDLE_SLEEP)
                    continue
                _idle_rounds = 0
                await _run_one(session, job)
                _processed += 1
        except asyncio.CancelledError:
            raise
        except Exception as e:
            msg = str(e)
            if "no such table" in msg:
                if not _warned_missing_table:
                    print("[MemoirWorker] memoir_jobs 表不存在，worker 暂停（重启服务或跑 init 建表）")
                    _warned_missing_table = True
                await asyncio.sleep(_MISSING_TABLE_SLEEP)
                continue
            print(f"[MemoirWorker] 循环异常：{type(e).__name__}: {e}")
            traceback.print_exc()
            await asyncio.sleep(_IDLE_SLEEP)


async def _heal(session: AsyncSession) -> int:
    """补排「状态说该干、队列里却没任务」的死记录。

    🔴 为什么必须有这个（2026-11-26 真实事故）：

        上传接口做两件事：① 落一条 recording（status=asr_pending）② enqueue 一个 asr 任务。
        这两步不是一个原子操作。任何一环断掉 —— 旧版本代码根本没写 enqueue、
        进程正好重启、数据库抖动、任务被手工清过 —— 就会留下
        「asr_pending 但永远没有任务」的死记录：用户手机上一辈子显示「正在转写」，
        电脑其实**什么都没在干**。库里就真切存在 6 条这样的记录。

        用户对这件事的期待非常直白：「电脑收到了录音就可以自动转写，
        ASR 完全不需要判断和分析」。既然不需要判断，那就不该有卡住的机会 ——
        队列会空，就说明该补的没补。

    补齐范围：
        ① asr_pending 且没有活跃 asr 任务  → 补 asr（音频文件必须还在）
        不补 extract：新口径（2026-12-20）是转写完成后单段 > 500 字由 _do_asr 自动排；
        自愈这里不批量补历史 extract，避免一升级就给旧记录灌一堆模型任务。

    限流：一次最多补 3 条，避免积压半年后一上来灌几百个任务把显存打爆。
    """
    fixed = 0

    # ① 卡在「等转写」的
    stale_asr = (await session.execute(
        select(MemoirRecording)
        .where(MemoirRecording.status == "asr_pending")
        .order_by(MemoirRecording.recorded_at.asc())
        .limit(60)
    )).scalars().all()

    # 🔴 先按「同一段被传了多次」折叠，再补任务。
    #    真实事故：一段 30 分钟录音因为回执丢失被传了 6 次，库里 6 条 asr_pending。
    #    如果 6 条都补 ASR，就是拿同一个音频白跑 6 遍（每条几分钟 GPU）。
    #    判据与 chunked_upload 的查重口径一致：(pair_id, recorded_at, duration)。
    #    只保留最早那条去转写，其余标 duplicate —— 记录留着（是上传事故的凭证），
    #    但不再重复转写、也不删文件（文件由音频滚动清理按窗口处理）。
    groups: Dict[Any, list] = {}
    for rec in stale_asr:
        groups.setdefault((rec.pair_id, rec.recorded_at, rec.duration or 0), []).append(rec)

    for _key, members in groups.items():
        for dup in members[1:]:
            dup.status = "duplicate"
            dup.note = ((dup.note or "") +
                        " | 同一段重复上传，已自动合并，不再重复转写").strip(" |")
        if len(members) > 1:
            await session.commit()

    # 折叠完只处理「每组第一条」
    heads = [members[0] for members in groups.values()][:_HEAL_BATCH]
    for rec in heads:
        live = (await session.execute(
            select(MemoirJob.id).where(
                MemoirJob.job_type == "asr",
                MemoirJob.status.in_(("queued", "running")),
                cast(MemoirJob.payload, String).like(f"%{rec.id}%"),
            ).limit(1)
        )).first()
        if live:
            continue
        audio = (rec.audio_path or "").strip()
        # audio_path 存的是「相对项目根」的路径，必须按同一口径解析
        ap = Path(audio) if os.path.isabs(audio) else Path(jobs.PROJECT_ROOT) / audio
        if not audio or not ap.exists():
            # 音频没了就没法再转；标失败让人能看见原因，而不是永远「正在转写」
            rec.status = "failed"
            rec.note = (rec.note or "") + " | 音频文件已不在，无法转写（可重新上传）"
            await session.commit()
            continue
        await jobs.enqueue(
            session, rec.pair_id, "asr",
            {"recording_id": rec.id, "audio_path": audio,
             "ext": Path(audio).suffix.lstrip(".") or "wav",
             "recorded_at": rec.recorded_at.isoformat() if rec.recorded_at else None,
             "duration": rec.duration or 0},
            priority=3,
        )
        fixed += 1

    # 不批量补历史 extract：新录音的自动提取在 _do_asr 末尾按 500 字阈值入队。
    return fixed


def start() -> bool:
    """启动 worker（幂等）。返回是否真的启动了。"""
    global _task
    if not ENABLED:
        print("[MemoirWorker] 已关闭（MEMOIR_WORKER_ENABLED=0）")
        return False
    if _task and not _task.done():
        return True
    try:
        _task = asyncio.create_task(_loop(), name="memoir-worker")
        print(f"[OK] MemoirWorker started (poll={POLL_SECONDS}s, 单任务串行)")
        return True
    except RuntimeError as e:
        print(f"[WARN] MemoirWorker 启动失败（无事件循环）：{e}")
        return False


async def stop() -> None:
    global _task
    if not _task:
        return
    _task.cancel()
    try:
        await _task
    except (asyncio.CancelledError, Exception):
        pass
    _task = None
    print("[OK] MemoirWorker stopped")


def status() -> Dict[str, Any]:
    return {
        "enabled": ENABLED,
        "running": bool(_task and not _task.done()),
        "poll_seconds": POLL_SECONDS,
        "processed": _processed,
        "last_error": _last_error,
    }
