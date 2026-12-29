"""回忆录导出 · db 的只读镜像 + 用户可见产物

镜像（可反复重跑、可删）：
    data/03_primary_memory/memoir/events/<event_id>.json
    data/03_primary_memory/memoir/meta.json

用户产物：
    exports/memoir/<title>_v<version>.md

事实源永远是数据库表；镜像只是给人看/给外部工具读的副本。
"""
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import MemoirEvent, MemoirEventPerson, MemoirPerson

PROJECT_ROOT = Path(__file__).resolve().parents[3]
MIRROR_DIR = PROJECT_ROOT / "data" / "03_primary_memory" / "memoir"
EXPORT_DIR = PROJECT_ROOT / "exports" / "memoir"


def _dump(obj: Any, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


async def export_events_mirror(session: AsyncSession, pair_id: int) -> Dict[str, Any]:
    """把某 pair 的全部非归档事件导出成 JSON 镜像。"""
    events = (await session.execute(
        select(MemoirEvent).where(
            MemoirEvent.pair_id == pair_id,
            MemoirEvent.status.notin_(("archived", "merged", "invalid")),
        )
    )).scalars().all()

    ids = [e.id for e in events]
    rows = (await session.execute(
        select(MemoirEventPerson.event_id, MemoirPerson.name, MemoirEventPerson.role,
               MemoirEventPerson.is_primary)
        .join(MemoirPerson, MemoirPerson.id == MemoirEventPerson.person_id)
        .where(MemoirEventPerson.event_id.in_(ids))
    )).all() if ids else []

    people_map: Dict[str, list] = {}
    for event_id, name, role, is_primary in rows:
        people_map.setdefault(event_id, []).append(
            {"name": name, "role": role, "is_primary": bool(is_primary)}
        )

    out_dir = MIRROR_DIR / "events"
    out_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for e in events:
        _dump({
            "id": e.id,
            "pair_id": e.pair_id,
            "time_label": e.time_label,
            "year_start": e.year_start,
            "year_end": e.year_end,
            "month_start": e.month_start,
            "time_precision": e.time_precision,
            "summary": e.summary,
            "content": e.content,
            "original_quote": e.original_quote,
            "quote_offset": e.quote_offset,
            "emotion": e.emotion,
            "chapter": e.chapter,
            "status": e.status,
            "people": people_map.get(e.id, []),
        }, out_dir / f"{e.id}.json")
        count += 1

    meta = {
        "pair_id": pair_id,
        "events": count,
        "by_status": {},
        "note": "db 的只读镜像，事实源为 companion.db.memoir_events",
    }
    for e in events:
        meta["by_status"][e.status] = meta["by_status"].get(e.status, 0) + 1
    _dump(meta, MIRROR_DIR / "meta.json")
    return {"pair_id": pair_id, "exported": count, "dir": str(out_dir)}


def export_doc(doc: Dict[str, Any]) -> str:
    """把一篇生成稿写成 md 文件，返回路径。"""
    title = (doc.get("title") or "untitled").replace("/", "_").replace("\\", "_")
    path = EXPORT_DIR / f"{title}_v{doc.get('version', 1)}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc.get("content") or "", encoding="utf-8")
    return str(path)
