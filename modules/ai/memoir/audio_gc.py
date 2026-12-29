"""回忆录·音频滚动清理（7 天 / 30 条）

🔴 口径（2026-11-26 用户定）：

    「音频只在录音上传转写这时作为媒介，之后音频就不需要了，
      音频滚动窗（7天30条）外电脑上和手机上都要删除，不用留。」

    也就是说：音频只是「上传 → 转写」这一段的载体。一旦转写稿落盘，
    真正的素材就已经是文本了，音频留着只占空间。手机端也在同一口径下清理
    （`UploadQueue.cleanup`，7 天 / 30 条）。

安全边界（**这几条不能破**）：
1. 只删「已经转写成功」的音频：`status in (transcribed, extracted, reviewed)`
   且 `transcript_path` 非空。转写没成功的、失败的、还在排队的，一律不碰 ——
   音频是它们唯一的素材来源，删了就真丢了。
2. 只删文件，不删记录。`memoir_recordings` 那行留着（它是事件的出处、也是
   「这半小时我说过话」的凭证），只把 `audio_path` 置空并留一笔 note。
3. 默认 dry-run。`--commit` 才真删。

用法：
    python -m modules.ai.memoir.audio_gc                 # 只看会删什么
    python -m modules.ai.memoir.audio_gc --commit        # 真删
    python -m modules.ai.memoir.audio_gc --days 7 --keep 30 --pair 1 --commit
"""
import argparse
import asyncio
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import MemoirRecording

PROJECT_ROOT = Path(__file__).resolve().parents[3]

DEFAULT_KEEP_DAYS = 7
DEFAULT_KEEP_COUNT = 30
# 只有这些状态代表「转写稿已经到手」，音频可以放手
_FINISHED = ("transcribed", "extracted", "reviewed")


def resolve_audio(audio_path: Optional[str]) -> Optional[Path]:
    """把库里的 audio_path 解析成真实文件路径。

    历史包袱：这个字段存过三种口径 —— 绝对路径、相对项目根、相对 modules/。
    按「绝对优先、否则拼项目根」处理，拼不出来就当找不到（不误删）。
    """
    raw = (audio_path or "").strip()
    if not raw:
        return None
    p = Path(raw)
    return p if p.is_absolute() else PROJECT_ROOT / p


async def gc(
    session: AsyncSession,
    *,
    pair_id: Optional[int] = None,
    keep_days: int = DEFAULT_KEEP_DAYS,
    keep_count: int = DEFAULT_KEEP_COUNT,
    dry_run: bool = True,
) -> Dict[str, Any]:
    q = select(MemoirRecording).where(MemoirRecording.audio_path.is_not(None))
    if pair_id:
        q = q.where(MemoirRecording.pair_id == pair_id)
    q = q.order_by(MemoirRecording.recorded_at.desc())
    rows: List[MemoirRecording] = list((await session.execute(q)).scalars().all())

    now = datetime.utcnow()
    cutoff = now - timedelta(days=keep_days)

    kept_window = 0
    deleted = 0
    freed = 0
    skipped_untranscribed = 0
    missing = 0
    details: List[Dict[str, Any]] = []

    for idx, rec in enumerate(rows):
        # 滚动窗内（最近 keep_count 条 或 最近 keep_days 天）一律保留
        in_count_window = idx < keep_count
        in_time_window = rec.recorded_at is not None and rec.recorded_at >= cutoff
        if in_count_window or in_time_window:
            kept_window += 1
            continue

        # 还没转写成功的不动
        if rec.status not in _FINISHED or not (rec.transcript_path or "").strip():
            skipped_untranscribed += 1
            continue

        f = resolve_audio(rec.audio_path)
        if f is None or not f.exists():
            missing += 1
            # 文件本来就不在了：顺手把死路径清掉，免得反复扫
            if not dry_run:
                rec.audio_path = None
                rec.note = ((rec.note or "") + " | 音频文件已不在（清理时发现）").strip(" |")
                await session.commit()
            continue

        size = 0
        try:
            size = f.stat().st_size
        except OSError:
            size = 0

        if dry_run:
            deleted += 1
            freed += size
            details.append({"recording_id": rec.id, "file": str(f), "bytes": size,
                            "recorded_at": rec.recorded_at.isoformat() if rec.recorded_at else None})
            continue

        try:
            f.unlink(missing_ok=True)
            deleted += 1
            freed += size
            rec.audio_path = None
            rec.note = ((rec.note or "") + " | 音频已按滚动窗清理（转写稿仍在）").strip(" |")
            await session.commit()
        except OSError as e:
            print(f"[audio_gc] 删不掉 {f}：{e}")

    return {
        "pair_id": pair_id,
        "dry_run": dry_run,
        "window": f"{keep_days} 天 / {keep_count} 条",
        "total_with_audio": len(rows),
        "kept_in_window": kept_window,
        "deleted": deleted,
        "freed_mb": round(freed / 1024 / 1024, 1),
        "skipped_untranscribed": skipped_untranscribed,
        "missing_file": missing,
        "details": details[:50],
    }


async def gc_all_pairs(**kw) -> Dict[str, Any]:
    """给 worker 定时调用：不分 pair，一把扫。"""
    from core.database import AsyncSessionLocal
    async with AsyncSessionLocal() as session:
        return await gc(session, **kw)


async def _main(args) -> None:
    from core.database import AsyncSessionLocal
    async with AsyncSessionLocal() as session:
        out = await gc(
            session,
            pair_id=args.pair,
            keep_days=args.days,
            keep_count=args.keep,
            dry_run=not args.commit,
        )
    print(f"窗口 {out['window']}｜有音频的记录 {out['total_with_audio']} 条")
    print(f"窗口内保留 {out['kept_in_window']} 条")
    print(f"{'将删除' if out['dry_run'] else '已删除'} {out['deleted']} 条，"
          f"释放 {out['freed_mb']} MB")
    print(f"未转写成功而跳过 {out['skipped_untranscribed']} 条｜文件已不在 {out['missing_file']} 条")
    for d in out["details"]:
        print(f"  - {d['recording_id'][:8]} {round(d['bytes']/1024/1024,1)}MB {d['file']}")
    if out["dry_run"]:
        print("\n（dry-run，没有真删。加 --commit 执行）")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="音频滚动清理（7天/30条）")
    ap.add_argument("--days", type=int, default=DEFAULT_KEEP_DAYS)
    ap.add_argument("--keep", type=int, default=DEFAULT_KEEP_COUNT)
    ap.add_argument("--pair", type=int, default=None)
    ap.add_argument("--commit", action="store_true", help="真删（默认只统计）")
    asyncio.run(_main(ap.parse_args()))
