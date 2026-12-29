"""APP 长录音分片上传（2026-11-24）

为什么需要（血泪教训，别再删这段注释）：
    Cloudflare 隧道对 >几 MB 的 POST body 会直接掐断，返回 502，
    请求根本到不了 uvicorn。实测 1MB→200、5MB→502，手机 51MB 传一整天
    从未成功。整段上传这条路在本机公网链路下是死路。

解法：
    手机端把长录音切成 ≤1MB 的小片逐片上传，本模块按 upload_id 收集，
    最后一片到齐后按序拼成完整 WAV，走和整段上传一样的落库 + ASR 入队。

    分片临时目录：data/02_preprocess_cache/chunked_upload/<upload_id>/
    拼接完成后删除该目录；未完成的碎片由 worker/清理脚本按时间回收。
"""
import asyncio
import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import File, HTTPException, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import MemoirRecording

from .timeutil import local_dt

CHUNK_ROOT = Path(__file__).resolve().parents[2] / "data" / "02_preprocess_cache" / "chunked_upload"
# 已拼好的 upload_id 记账（2026-11-26）
#   为什么需要：APP 传完最后一片后如果响应丢了（隧道 502 / 手机切网），
#   它会当成失败从头再传一遍，而服务端此时已经落库 → 同一段录音多出 N 条记录
#   （真实事故：一段 30 分钟录音变成 6 条 54.93MB，全卡在 asr_pending）。
#   记一个 upload_id → recording_id 的小文件，重复上传直接回原有的记录号，彻底消灭重复。
DONE_ROOT = CHUNK_ROOT.parent / "chunked_done"
APP_ROOT = Path(__file__).resolve().parents[2]
# 🔴 2026-11-26 修：成品音频必须落在**项目根**的 data/ 下。
#    原来这里写 parents[2]（= modules/），新录音全跑到 modules/data/01_raw_upload/ 里，
#    跟 11-24 之前的老记录（JS-companion/data/01_raw_upload/）分居两处 ——
#    备份漏、清理漏、按路径找不到文件。中间产物（分片/done 标记）仍然留在
#    modules/data/ 下不动：改了会让已存在的 done 标记失效，手机会整段重传。
PROJECT_ROOT = Path(__file__).resolve().parents[3]
AUDIO_DIR = PROJECT_ROOT / "data" / "01_raw_upload" / "audio_wav"
MAX_CHUNK_BYTES = 2 * 1024 * 1024   # 单片硬上限 2MB（留余量，实际手机切 1MB）
MAX_CHUNKS = 2000                    # 防呆：2000 片 × 1MB = 2GB，够了

# 同一 upload_id 的「拼接」串行化（进程内即可，服务是单进程 uvicorn）
_assemble_locks: Dict[str, asyncio.Lock] = {}


def _chunk_dir(upload_id: str) -> Path:
    return CHUNK_ROOT / upload_id


def _done_file(upload_id: str) -> Path:
    return DONE_ROOT / f"{upload_id}.json"


def read_done(upload_id: str) -> Optional[Dict[str, Any]]:
    """这个 upload_id 是否已经拼好过；是则返回 {recording_id,...}，否则 None。"""
    p = _done_file(upload_id)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write_done(upload_id: str, recording_id: str, total: int, filename: str) -> None:
    DONE_ROOT.mkdir(parents=True, exist_ok=True)
    _done_file(upload_id).write_text(
        json.dumps(
            {
                "recording_id": recording_id,
                "total": total,
                "filename": filename,
                "at": datetime.utcnow().isoformat(),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def received_indexes(upload_id: str) -> List[int]:
    d = _chunk_dir(upload_id)
    if not d.is_dir():
        return []
    out: List[int] = []
    for p in d.glob("*.part"):
        try:
            out.append(int(p.stem))
        except ValueError:
            continue
    return sorted(out)


def first_missing(indexes: List[int], total: int) -> int:
    """第一个还没到的分片序号；全齐了返回 total。"""
    have = set(indexes)
    for i in range(total):
        if i not in have:
            return i
    return total


async def chunk_status(upload_id: str, total: Optional[int] = None) -> Dict[str, Any]:
    """给 APP 查进度用：已拼好 / 已收到几片 / 该从第几片续传。

    为什么要有这个接口：57MB 走公网隧道要十几分钟，中途断一次就从第 0 片重来，
    这段 30 分钟的录音永远传不完。有了 next_index，APP 重试时能接着传。
    """
    if not upload_id or not all(c.isalnum() or c in "-_" for c in upload_id):
        raise HTTPException(status_code=400, detail="upload_id 不合法")
    done = read_done(upload_id)
    if done:
        return {
            "status": "done",
            "upload_id": upload_id,
            "recording_id": done.get("recording_id"),
            "received": done.get("total") or 0,
            "total": done.get("total") or 0,
            "next_index": done.get("total") or 0,
        }
    idx = received_indexes(upload_id)
    t = total or (max(idx) + 1 if idx else 0)
    return {
        "status": "partial" if idx else "empty",
        "upload_id": upload_id,
        "received": len(idx),
        "total": t,
        "next_index": first_missing(idx, t) if t else 0,
    }


async def receive_chunk(
    session: AsyncSession,
    *,
    file: UploadFile,
    upload_id: str,
    index: int,
    total: int,
    filename: str,
    recorded_at: Optional[str],
    duration: int,
    app_id: str,
    pair_id: int,
) -> Dict[str, Any]:
    """收一片；全部到齐则拼接、落库、入队 ASR，返回与整段上传兼容的结构。"""
    # ── 参数校验（upload_id 只能是无害字符，防目录穿越）──────────────
    if not upload_id or not all(c.isalnum() or c in "-_" for c in upload_id):
        raise HTTPException(status_code=400, detail="upload_id 不合法")
    if index < 0 or total < 1 or index >= total or total > MAX_CHUNKS:
        raise HTTPException(status_code=400, detail="分片序号不合法")

    # ── 幂等：这个 upload_id 已经拼好了，直接回原记录号 ──────────────
    done = read_done(upload_id)
    if done:
        return {
            "status": "done",
            "recording_id": done.get("recording_id"),
            "chars": 0,
            "asr_engine": "pending",
            "note": "这段录音之前已经传完并入库，这次直接复用，不会重复建记录",
            "duplicate": True,
        }

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=422, detail="空分片")
    if len(raw) > MAX_CHUNK_BYTES:
        raise HTTPException(status_code=413, detail=f"分片超过 {MAX_CHUNK_BYTES} 字节")

    d = _chunk_dir(upload_id)
    d.mkdir(parents=True, exist_ok=True)
    part = d / f"{index:05d}.part"
    # 重复片（APP 重试）直接覆盖，幂等
    part.write_bytes(raw)

    present = sorted(p.name for p in d.glob("*.part"))
    if len(present) < total:
        idx = received_indexes(upload_id)
        return {
            "status": "partial",
            "upload_id": upload_id,
            "received": len(present),
            "total": total,
            # 不再是 len(present)：乱序/重传时会指错，必须给「真正缺的那一片」
            "next_index": first_missing(idx, total),
        }

    # ── 全部到齐：按序拼成完整文件 ──────────────────────────────────
    # 同一 upload_id 的拼接串行化（进程内锁）：两片同时在服务端判定「齐了」时，
    # 不加锁会各拼一遍、各插一条记录 —— 又是重复记录。单进程 uvicorn 够用。
    lock = _assemble_locks.setdefault(upload_id, asyncio.Lock())
    async with lock:
        done = read_done(upload_id)          # 等锁期间别人可能已经拼完了
        if done:
            return {
                "status": "done",
                "recording_id": done.get("recording_id"),
                "chars": 0,
                "asr_engine": "pending",
                "note": "这段录音已经入库，直接复用",
                "duplicate": True,
            }
        return await _assemble(
            session, d=d, upload_id=upload_id, total=total, filename=filename,
            recorded_at=recorded_at, duration=duration, app_id=app_id, pair_id=pair_id,
        )


async def _assemble(
    session: AsyncSession,
    *,
    d: Path,
    upload_id: str,
    total: int,
    filename: str,
    recorded_at: Optional[str],
    duration: int,
    app_id: str,
    pair_id: int,
) -> Dict[str, Any]:
    present = sorted(p.name for p in d.glob("*.part"))
    if len(present) < total:
        idx = received_indexes(upload_id)
        return {
            "status": "partial",
            "upload_id": upload_id,
            "received": len(present),
            "total": total,
            "next_index": first_missing(idx, total),
        }

    ext = (filename or "audio.wav").rsplit(".", 1)[-1].lower()
    if ext not in ("wav", "mp3", "m4a", "aac", "webm", "ogg", "pcm", "opus"):
        ext = "wav"
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    audio_path = AUDIO_DIR / app_id / (
        f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.{ext}"
    )
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    with audio_path.open("wb") as out:
        for name in present:
            out.write((d / name).read_bytes())

    # ── 内容级幂等：这一段是不是早就传上来过？ ────────────────────────
    # 老版本 APP 没有「先查进度」这一步，传完后回执丢了就当失败、整段重传，
    # 结果同一段 30 分钟录音在库里变成 6 条 54.93MB（2026-11-26 实际事故，sha256 完全一致）。
    # 同一个录音的 recorded_at 秒级相同、duration 相同，用这两个当指纹即可拦住重复，
    # 不必算 57MB 的哈希；顺手把这一版刚拼出来的临时文件删掉。
    if recorded_at:
        try:
            rec_dt = local_dt(recorded_at)
        except ValueError:
            rec_dt = None
        if rec_dt is not None:
            dup = (await session.execute(
                select(MemoirRecording).where(
                    MemoirRecording.pair_id == pair_id,
                    MemoirRecording.recorded_at == rec_dt,
                    MemoirRecording.duration == (duration or 0),
                    MemoirRecording.status != "archived",
                ).limit(1)
            )).scalar_one_or_none()
            if dup is not None:
                audio_path.unlink(missing_ok=True)
                _write_done(upload_id, dup.id, total, filename or "audio.wav")
                for p in d.glob("*.part"):
                    p.unlink(missing_ok=True)
                try:
                    d.rmdir()
                except OSError:
                    pass
                return {
                    "status": "done",
                    "recording_id": dup.id,
                    "chars": 0,
                    "asr_engine": "pending",
                    "note": "这段录音之前已经传过（同一时间同一时长），复用原记录，没有重复建",
                    "duplicate": True,
                }

    rec = MemoirRecording(
        id=uuid.uuid4().hex,
        pair_id=pair_id,
        audio_path=str(audio_path),
        transcript_path=None,
        transcript_chars=0,
        duration=duration or 0,
        recorded_at=local_dt(recorded_at) or datetime.now(),
        source_type="app",
        status="asr_pending",
        note=f"app:{app_id}:chunked",
    )
    session.add(rec)
    await session.commit()

    # 立刻记账：APP 之后重传同一 upload_id 一律回这个记录号，不再新建
    _write_done(upload_id, rec.id, total, filename or "audio.wav")

    await apps_svc_touch(session, app_id)

    # 入队后台 ASR（落库，进程重启不丢）
    from . import jobs as jobs_svc
    # 一律用绝对路径进队列：模块里 audio_path 的「相对谁」口径已经变过一次，
    # 存相对路径迟早又指错地方（jobs 侧对绝对路径是原样使用）。
    abs_audio = str(audio_path)
    asr_job = await jobs_svc.enqueue(
        session, pair_id, "asr",
        {"recording_id": rec.id, "audio_path": abs_audio,
         "ext": ext, "recorded_at": recorded_at, "duration": duration or 0,
         "app_id": app_id, "lane": "auto"},
    )

    # 清理碎片
    for p in d.glob("*.part"):
        p.unlink(missing_ok=True)
    try:
        d.rmdir()
    except OSError:
        pass

    return {
        "status": "done",
        "recording_id": rec.id,
        "chars": 0,
        "asr_engine": "pending",
        "job": asr_job,
        "note": "分片已拼成完整录音，转写在后台进行中",
    }


async def apps_svc_touch(session: AsyncSession, app_id: str) -> None:
    """复用现有 apps.touch，局部 import 避免循环。"""
    from . import apps
    await apps.touch(session, app_id)
