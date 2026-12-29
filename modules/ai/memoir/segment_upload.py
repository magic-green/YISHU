"""APP 录音「按停顿切段」边录边传（2026-12-06）

为什么又加一套（和 chunked_upload 的区别，别搞混）：
    chunked_upload = 一段**已经录完**的长录音，按 256KB 机械切片，
                    全部到齐才拼、才入库。痛点：20 分钟 = 150 片，
                    任何一片长期失败整段就永远传不完。
    segment_upload = 录音**还在进行**时，口述人停顿 ≥8 秒就把"刚说完的这一段"
                    单独编码成 AAC 送上来。一段 20 分钟的口述通常是
                    8~12 个自然段，每段 300~800KB，一次 POST 就完，
                    不用切片、不用等录完、断了只补那一段。

    两者落在同一个上传台账（DONE_ROOT）上，所以「传完了」这件事只认一次，
    不会因为走不同接口而重复建记录。

为什么是 AAC / .aac（ADTS）：
    · 16kHz/单声道/16bit PCM = 32KB/s，22 分钟 42MB —— 这就是「传不上去」的根。
    · AAC-LC 32kbps 同样内容 5.3MB，小 8 倍。
    · ADTS 是**裸帧流**，按字节顺序直接拼起来就是合法音频（不像 m4a 各有各的 moov），
      所以服务端拼段只需要 open('ab') 一个个写，不需要重封装。
    · ffmpeg / faster-whisper 都直接吃 .aac，转写链路零改动。

分段落盘：data/02_preprocess_cache/segments/<upload_id>/<index:05d>.seg

2026-12-06 追加：鸿蒙端没有离线 PCM→AAC 编码（@ohos.multimedia.media 只给
AVRecorder 一个 audioEncoder 字段，没有 createAvCodecByMime），所以鸿蒙走
**裸 PCM 分片直传**：客户端每段送上来的是不含头的 16k/单声道/S16 字节流
（filename 以 .pcm 结尾）。拼完之后由服务端补一个 44 字节 WAV 头、按 .wav 落盘，
转写链路完全不用改（worker 认 Path(audio).suffix）。
"""
import asyncio
import json
import struct
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import File, HTTPException, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import MemoirRecording

from .timeutil import local_dt

APP_ROOT = Path(__file__).resolve().parents[3]
SEG_ROOT = APP_ROOT / "data" / "02_preprocess_cache" / "segments"
# 与 chunked_upload 同一本台账：同一个 upload_id 只认一次成品
DONE_ROOT = APP_ROOT / "modules" / "data" / "02_preprocess_cache" / "chunked_done"
AUDIO_DIR = APP_ROOT / "data" / "01_raw_upload" / "audio_wav"

# .aac 是主用；其余是为了「编码失败退回 WAV 直传」这条兜底路
ALLOWED_EXT = ("aac", "m4a", "wav", "pcm", "opus", "ogg", "mp3")
MAX_SEG_BYTES = 8 * 1024 * 1024      # 单段硬上限 8MB（32kbps 下约 33 分钟，正常远小于此）
MAX_SEGMENTS = 500                   # 防呆

_assemble_locks: Dict[str, asyncio.Lock] = {}

# 裸 PCM 分片补 WAV 头用的参数（与双端录音参数一致：16kHz / mono / 16bit）
PCM_SAMPLE_RATE = 16000
PCM_CHANNELS = 1
PCM_BITS = 16
PCM_BYTES_PER_SEC = PCM_SAMPLE_RATE * PCM_CHANNELS * PCM_BITS // 8   # 32000 B/s


def wav_header(data_len: int) -> bytes:
    """44 字节标准 WAV 头（PCM16 / mono / 16k），data_len = 后面的裸 PCM 字节数。"""
    block_align = PCM_CHANNELS * PCM_BITS // 8
    return (
        b"RIFF" + struct.pack("<I", 36 + data_len) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, PCM_CHANNELS, PCM_SAMPLE_RATE,
                                PCM_BYTES_PER_SEC, block_align, PCM_BITS)
        + b"data" + struct.pack("<I", data_len)
    )


def _seg_dir(upload_id: str) -> Path:
    return SEG_ROOT / upload_id


def _done_file(upload_id: str) -> Path:
    return DONE_ROOT / f"{upload_id}.json"


def _valid_id(upload_id: str) -> bool:
    return bool(upload_id) and all(c.isalnum() or c in "-_" for c in upload_id)


def read_done(upload_id: str) -> Optional[Dict[str, Any]]:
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
            {"recording_id": recording_id, "total": total,
             "filename": filename, "at": datetime.utcnow().isoformat()},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def received_indexes(upload_id: str) -> List[int]:
    d = _seg_dir(upload_id)
    if not d.is_dir():
        return []
    out: List[int] = []
    for p in d.glob("*.seg"):
        try:
            out.append(int(p.stem))
        except ValueError:
            continue
    return sorted(out)


async def segment_status(upload_id: str) -> Dict[str, Any]:
    """APP 续传前先问一句：这段已经收到几段、成品建了没有。"""
    if not _valid_id(upload_id):
        raise HTTPException(status_code=400, detail="upload_id 不合法")
    done = read_done(upload_id)
    if done:
        return {"status": "done", "upload_id": upload_id,
                "recording_id": done.get("recording_id"),
                "received": done.get("total") or 0,
                "next_index": (done.get("total") or 0)}
    idx = received_indexes(upload_id)
    return {"status": "partial" if idx else "empty", "upload_id": upload_id,
            "received": len(idx), "next_index": (max(idx) + 1 if idx else 0)}


async def receive_segment(
    session: AsyncSession,
    *,
    file: UploadFile,
    upload_id: str,
    index: int,
    final: bool,
    filename: str,
    recorded_at: Optional[str],
    duration: int,
    app_id: str,
    pair_id: int,
) -> Dict[str, Any]:
    """收一段。

    final=False → 存盘、回执，不建记录（录音还在继续，后面还有）；
    final=True  → 收完这一段，把 <upload_id>/ 下所有段按序号拼成一个成品音频，
                  落 memoir_recordings + 入队 ASR。
    """
    if not _valid_id(upload_id):
        raise HTTPException(status_code=400, detail="upload_id 不合法")
    if index < 0 or index >= MAX_SEGMENTS:
        raise HTTPException(status_code=400, detail="段序号不合法")

    done = read_done(upload_id)
    if done:
        return {"status": "done", "recording_id": done.get("recording_id"),
                "chars": 0, "asr_engine": "pending", "duplicate": True,
                "note": "这段录音之前已经传完并入库，直接复用，不会重复建记录"}

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=422, detail="空音频段")
    if len(raw) > MAX_SEG_BYTES:
        raise HTTPException(status_code=413, detail=f"音频段超过 {MAX_SEG_BYTES} 字节")

    ext = (filename or "s.aac").rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED_EXT:
        ext = "aac"

    d = _seg_dir(upload_id)
    d.mkdir(parents=True, exist_ok=True)
    # 重复段（APP 重试）直接覆盖，幂等
    (d / f"{index:05d}.seg").write_bytes(raw)
    (d / f"{index:05d}.ext").write_text(ext, encoding="utf-8")

    if not final:
        return {"status": "partial", "upload_id": upload_id,
                "received": len(received_indexes(upload_id)),
                "next_index": index + 1,
                "note": f"第 {index + 1} 段已收到"}

    # 同一 upload_id 拼接串行化（两段几乎同时判 final 时不加锁会各拼一遍）
    lock = _assemble_locks.setdefault(upload_id, asyncio.Lock())
    async with lock:
        done = read_done(upload_id)
        if done:
            return {"status": "done", "recording_id": done.get("recording_id"),
                    "chars": 0, "asr_engine": "pending", "duplicate": True,
                    "note": "这段录音已经入库，直接复用"}
        return await _assemble(session, d=d, upload_id=upload_id, filename=filename,
                               recorded_at=recorded_at, duration=duration,
                               app_id=app_id, pair_id=pair_id)


async def _assemble(
    session: AsyncSession, *, d: Path, upload_id: str, filename: str,
    recorded_at: Optional[str], duration: int, app_id: str, pair_id: int,
) -> Dict[str, Any]:
    idx = received_indexes(upload_id)
    if not idx:
        raise HTTPException(status_code=409, detail="还没有收到任何音频段")

    gaps = [i for i in range(0, max(idx) + 1) if i not in set(idx)]
    # 缺段不致命：把收到的按序拼上，宁可少一句，也不能把整段丢掉
    exts = [(d / f"{i:05d}.ext").read_text(encoding="utf-8").strip()
            if (d / f"{i:05d}.ext").exists() else "aac" for i in idx]
    # 混格式（前面 aac、后面 wav 的兜底路）拼不起来，统一按第一段的扩展名存，
    # 并把这种情况记在 note 里，转写失败时能追。
    ext = exts[0] if exts else "aac"
    mixed = len(set(exts)) > 1
    # 🔴 裸 PCM 段是没有头的字节流，按 .pcm 命名送上来；拼完必须补 44 字节 WAV 头
    #    并改名成 .wav 落盘 —— 否则 ffmpeg / faster-whisper 拿到的是一堆认不出的裸字节
    #    （worker 用 Path(audio).suffix 取格式，改名就不用动转写链路）。
    is_pcm = ext == "pcm"
    out_ext = "wav" if is_pcm else ext

    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    audio_path = AUDIO_DIR / app_id / (
        f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.{out_ext}")
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    seg_paths = [d / f"{i:05d}.seg" for i in idx]
    with audio_path.open("wb") as out:
        if is_pcm:
            # 先把总长算出来，才能写正确的 RIFF/data 长度字段
            out.write(wav_header(sum(p.stat().st_size for p in seg_paths)))
        for p in seg_paths:
            out.write(p.read_bytes())

    # ── 内容级幂等：同一时间同一时长视为同一段（与 chunked_upload 同口径）──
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
                _write_done(upload_id, dup.id, len(idx), filename or "s.aac")
                _cleanup(d)
                return {"status": "done", "recording_id": dup.id, "chars": 0,
                        "asr_engine": "pending", "duplicate": True,
                        "note": "这段录音之前已经传过（同一时间同一时长），复用原记录"}

    dur = duration or 0
    if dur <= 0:
        # 客户端没给时长就用字节数兜底估：AAC 32kbps → 每秒 4KB；裸 PCM → 每秒 32KB
        try:
            size = max(0, audio_path.stat().st_size)
            dur = int(size / (PCM_BYTES_PER_SEC if is_pcm else 4000))
        except OSError:
            dur = 0

    rec = MemoirRecording(
        id=uuid.uuid4().hex, pair_id=pair_id, audio_path=str(audio_path),
        transcript_path=None, transcript_chars=0, duration=dur,
        recorded_at=local_dt(recorded_at) or datetime.now(),
        source_type="app", status="asr_pending",
        note=f"app:{app_id}:segmented" + ("|pcm" if is_pcm else "")
             + (f"|mixed:{exts}" if mixed else "")
             + (f"|gaps:{gaps}" if gaps else ""),
    )
    session.add(rec)
    await session.commit()
    _write_done(upload_id, rec.id, len(idx), filename or f"s.{ext}")

    from . import apps as apps_svc
    await apps_svc.touch(session, app_id)

    from . import jobs as jobs_svc
    asr_job = await jobs_svc.enqueue(
        session, pair_id, "asr",
        {"recording_id": rec.id, "audio_path": str(audio_path), "ext": out_ext,
         "recorded_at": recorded_at, "duration": dur, "app_id": app_id,
         "lane": "auto"},
    )
    _cleanup(d)
    return {"status": "done", "recording_id": rec.id, "chars": 0,
            "asr_engine": "pending", "job": asr_job,
            "segments": len(idx), "gaps": gaps,
            "note": f"{len(idx)} 段已拼成整段录音，转写在后台进行中"}


def _cleanup(d: Path) -> None:
    for p in d.glob("*.seg"):
        p.unlink(missing_ok=True)
    for p in d.glob("*.ext"):
        p.unlink(missing_ok=True)
    try:
        d.rmdir()
    except OSError:
        pass
