"""回忆录关系图谱导出（person ↔ person，可选 ego 中心节点）

为什么不能照「同一事件共现就连边」直接做：
    一场婚礼 50 人 → C(50,2)=1225 条边，力导向图会糊成一团。
    真实可读的图谱只画「反复一起出现」的关系。

边权重：
    weight = 共同事件数 + (两边都是核心人物的同场次数)
    默认 min_weight=1 —— 同场过就连线；调高只隐藏弱关系，**不会删掉人物节点**。

ego 模式（ego=1）：
    额外加一个中心节点「我」，与每个人连一条边（weight=该人出现的事件数）。
    回忆录是**一个人的一生**，有中心的图才看得出"我的圈子长什么样"；
    没有中心节点时，人物之间会散成一堆孤立小团。

节点上带的信息（前端要能直接画、直接点开看）：
    event_count  出现的事件数（决定节点大小）
    first/last_year  首次/最后出现的年份（决定横向位置或年代筛选）
    chapters     他出现在哪些人生阶段（决定颜色）
    event_ids    最多 5 条代表事件（点击直接拉详情）
"""
import json
import uuid
from itertools import combinations
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import (
    MemoirEvent, MemoirEventPerson, MemoirGraphSnapshot, MemoirPerson, MemoirPlace,
)
from .ingest import SELF_ALIASES
from . import periods as periods_svc

# 单个事件参与人数上限：超过就截断（防呆，正常事件不会有这么多人）
MAX_PEOPLE_PER_EVENT = 30
# 每个节点回传的代表事件数上限（前端点击用，不要全量）
MAX_EVENT_IDS_PER_NODE = 5
EGO_ID = "__ego__"
EGO_NAME = "我"

# 方案 D：图谱 schema 版本 / 算法版本。旧 APP 用 org.json 忽略未知字段，
# 新字段（schema_version / node.type / layers）不会破坏现有展示。
GRAPH_SCHEMA_VERSION = 1
BUILDER_VERSION = "2026.11.27-v1"
DEFAULT_LAYERS = ("person",)   # 默认只出人物层，旧 APP 看到的图完全不变
ALL_LAYERS = ("person", "place", "period")


async def build_extra_layers(
    session: AsyncSession,
    pair_id: int,
    events: list,
    *,
    layers: tuple,
) -> Dict[str, Any]:
    """E1 地点层 + E2 时期层。只在 layers 显式包含时构造，默认返回空（旧 APP 不变）。

    events 行顺序：[id, status, year_start, chapter, summary, time_source, place_id, kind]
    边都是 layer 内部或跨层的新类型，weight 语义与人物共现边不同，前端按 type 区分。
    """
    out: Dict[str, Any] = {"extra_nodes": [], "extra_edges": [], "gaps": []}
    has_place = "place" in layers
    has_period = "period" in layers
    if not (has_place or has_period):
        return out

    # 事件 → 时期（E2）
    period_counts: Dict[str, int] = {}
    for e in events:
        period = periods_svc.assign_period(e[2]) if e[2] else None
        if period:
            period_counts[period] = period_counts.get(period, 0) + 1
    if has_period:
        for p in periods_svc.periods_for():
            node = dict(p)
            node["event_count"] = period_counts.get(p["name"], 0)
            node["approx"] = True  # 由出生年派生，天然是推算
            out["extra_nodes"].append(node)
        out["gaps"] = periods_svc.gap_report(period_counts)
        # 事件 → 时期的归属边（事件 id 做 source，前端点击能跳回事件）
        for e in events:
            period = periods_svc.assign_period(e[2]) if e[2] else None
            if period:
                out["extra_edges"].append({
                    "source": e[0], "target": f"period:{period}",
                    "type": "in_period", "weight": 1, "kind": e[7] or "episode",
                })

    # 事件 → 地点（E1）
    if has_place:
        place_ids = {e[6] for e in events if e[6]}
        pmap: Dict[str, Dict[str, Any]] = {}
        if place_ids:
            rows = (await session.execute(
                select(MemoirPlace.id, MemoirPlace.name, MemoirPlace.type,
                       MemoirPlace.aliases)
                .where(MemoirPlace.id.in_(place_ids))
            )).all()
            pmap = {r[0]: {"id": r[0], "name": r[1], "type_label": r[2],
                           "aliases": r[3] or []} for r in rows}
        place_counts: Dict[str, int] = {}
        for e in events:
            if e[6] in pmap:
                place_counts[e[6]] = place_counts.get(e[6], 0) + 1
        for pid, n in sorted(place_counts.items(), key=lambda x: -x[1]):
            node = dict(pmap[pid])
            node.update({"type": "place", "event_count": n})
            out["extra_nodes"].append(node)
        for e in events:
            if e[6] in pmap:
                out["extra_edges"].append({
                    "source": e[0], "target": e[6],
                    "type": "at_place", "weight": 1, "kind": e[7] or "episode",
                })
    return out


async def build_graph(
    session: AsyncSession,
    pair_id: int,
    *,
    min_weight: int = 1,
    include_pending: bool = True,
    max_people_per_event: int = MAX_PEOPLE_PER_EVENT,
    ego: bool = False,
    layers: tuple = DEFAULT_LAYERS,
) -> Dict[str, Any]:
    events_q = select(
        MemoirEvent.id, MemoirEvent.status, MemoirEvent.year_start,
        MemoirEvent.chapter, MemoirEvent.summary, MemoirEvent.time_source,
        MemoirEvent.place_id, MemoirEvent.kind,
    ).where(MemoirEvent.pair_id == pair_id)
    if include_pending:
        events_q = events_q.where(MemoirEvent.status.notin_(("archived", "merged", "invalid")))
    else:
        events_q = events_q.where(MemoirEvent.status == "confirmed")

    events = (await session.execute(events_q)).all()
    if not events:
        # 空库也要回一份结构完整的 stats，前端不必写空值分支
        return {"schema_version": GRAPH_SCHEMA_VERSION, "builder_version": BUILDER_VERSION,
                "layers": list(layers), "nodes": [], "edges": [],
                "extra_nodes": [], "extra_edges": [], "gaps": [],
                "stats": {"events": 0, "people": 0, "edges": 0,
                          "min_weight": min_weight, "ego": bool(ego),
                          "year_span": None, "year_min": None, "year_max": None,
                          "chapters": {}, "density": 0.0, "top_people": [],
                          "truncated_events": 0, "note": "还没有事件：先录一段音并抽取"}}

    event_ids = [e[0] for e in events]
    meta = {e[0]: {"status": e[1], "year": e[2], "chapter": e[3], "summary": e[4],
                   "time_source": e[5] if len(e) > 5 else None}
            for e in events}

    part_rows = (
        await session.execute(
            select(MemoirEventPerson.event_id, MemoirEventPerson.person_id, MemoirEventPerson.is_primary)
            .where(MemoirEventPerson.event_id.in_(event_ids))
        )
    ).all()

    by_event: Dict[str, List[tuple]] = {}
    for event_id, person_id, is_primary in part_rows:
        by_event.setdefault(event_id, []).append((person_id, bool(is_primary)))

    # 人物基础信息
    person_ids = {pid for _, pid, _ in part_rows}
    p_rows = (
        await session.execute(
            select(MemoirPerson.id, MemoirPerson.name, MemoirPerson.relation,
                   MemoirPerson.first_seen_year, MemoirPerson.status)
            .where(MemoirPerson.id.in_(person_ids))
        )
    ).all() if person_ids else []
    pmap = {r[0]: {"id": r[0], "name": r[1], "relation": r[2],
                   "first_seen_year": r[3], "status": r[4]} for r in p_rows}

    degree: Dict[str, int] = {}
    node_events: Dict[str, List[str]] = {}
    node_years: Dict[str, List[int]] = {}
    node_chapters: Dict[str, set] = {}
    node_approx: Dict[str, bool] = {}   # 方案 B.6：关联事件存在推断年份 → 节点的年代是约数
    edges: Dict[tuple, Dict[str, Any]] = {}
    truncated_events = 0

    for event_id, people in by_event.items():
        info = meta.get(event_id) or {}
        for pid, _ in people:
            degree[pid] = degree.get(pid, 0) + 1
            node_events.setdefault(pid, [])
            if len(node_events[pid]) < MAX_EVENT_IDS_PER_NODE:
                node_events[pid].append(event_id)
            if info.get("year"):
                node_years.setdefault(pid, []).append(int(info["year"]))
            if info.get("chapter"):
                node_chapters.setdefault(pid, set()).add(info["chapter"])
            if info.get("time_source") == "inferred":
                node_approx[pid] = True

        if len(people) < 2:
            continue

        if len(people) > max_people_per_event:
            people = people[:max_people_per_event]
            truncated_events += 1

        for (a, a_primary), (b, b_primary) in combinations(people, 2):
            key = (a, b) if a < b else (b, a)
            e = edges.setdefault(
                key,
                {"source": key[0], "target": key[1], "weight": 0,
                 "event_ids": [], "status": None},
            )
            e["weight"] += 1
            if a_primary and b_primary:
                e["weight"] += 1
            if len(e["event_ids"]) < 5:
                e["event_ids"].append(event_id)
            if e["status"] is None:
                e["status"] = info.get("status")

    kept = [e for e in edges.values() if e["weight"] >= min_weight]
    kept.sort(key=lambda x: -x["weight"])

    # 节点 = 所有出现在事件里的人物，**不是**从「连上边的人」反推。
    # 个人回忆录早期绝大多数事件只有 1 个当事人（例如「那年我进了农机厂」），
    # 人物之间根本没有边；若按边取节点就会「有 10 件事却图谱一片空白」。
    # min_weight 只过滤人物之间的线，不删除节点。
    nodes: List[Dict[str, Any]] = []
    for pid in degree:
        if pid not in pmap:
            continue
        # 兜底：历史数据里可能已经建过名叫「我」的人物，别在图上再出现一个「我」
        if (pmap[pid].get("name") or "").strip() in SELF_ALIASES:
            continue
        n = dict(pmap[pid])
        years = sorted(node_years.get(pid) or [])
        n["event_count"] = degree.get(pid, 0)
        n["first_year"] = years[0] if years else n.get("first_seen_year")
        n["last_year"] = years[-1] if years else n.get("first_seen_year")
        n["chapters"] = sorted(node_chapters.get(pid) or [])
        n["event_ids"] = node_events.get(pid) or []
        n["approx"] = bool(node_approx.get(pid))  # UI 据此用「约」显示 first/last_year
        n["type"] = "person"  # 方案 D：缺省类型，旧 APP 忽略该字段
        nodes.append(n)
    nodes.sort(key=lambda x: -(x.get("event_count") or 0))

    # ── ego 中心节点 ────────────────────────────────────────────────
    # 有事件就必须有「我」：一个人一生里可能没有任何「人物之间的线」，
    # 但一定有「我和他们」的线。
    if ego:
        years_all = [y for ys in node_years.values() for y in ys]
        if not years_all:
            years_all = [e[2] for e in events if e[2]]
        chapters_all = sorted({c for cs in node_chapters.values() for c in cs})
        nodes.insert(0, {
            "id": EGO_ID, "name": EGO_NAME, "relation": "本人", "status": "confirmed",
            "ego": True,
            "event_count": len(event_ids),
            "first_year": min(years_all) if years_all else None,
            "last_year": max(years_all) if years_all else None,
            "chapters": chapters_all,
            "event_ids": event_ids[:MAX_EVENT_IDS_PER_NODE],
            "approx": any(e.get("time_source") == "inferred" for e in meta.values()),
            "type": "person",
        })
        for n in nodes[1:]:
            kept.append({
                "source": EGO_ID, "target": n["id"], "weight": n["event_count"],
                "event_ids": n["event_ids"], "status": "ego",
            })

    # ── 统计（前端顶部概览直接用，不用自己算）────────────────────
    years = [e[2] for e in events if e[2]]
    chapter_counts: Dict[str, int] = {}
    for e in events:
        ch = e[3] or "未分章"
        chapter_counts[ch] = chapter_counts.get(ch, 0) + 1

    extra = await build_extra_layers(session, pair_id, events, layers=layers)

    return {
        "schema_version": GRAPH_SCHEMA_VERSION,
        "builder_version": BUILDER_VERSION,
        "layers": list(layers),
        "nodes": nodes,
        "edges": kept,
        "extra_nodes": extra["extra_nodes"],
        "extra_edges": extra["extra_edges"],
        "gaps": extra["gaps"],
        "stats": {
            "events": len(event_ids),
            "people": len([n for n in nodes if not n.get("ego")]),
            "edges": len([e for e in kept if e.get("status") != "ego"]),
            # 画面上实际画出来的线（含 ego 边）：只报 edges 会出现
            # 「明明有 4 条线，工具条写关系 0」的困惑
            "edges_total": len(kept),
            "min_weight": min_weight,
            "ego": bool(ego),
            "year_span": [min(years), max(years)] if years else None,
            "year_min": min(years) if years else None,
            "year_max": max(years) if years else None,
            "chapters": chapter_counts,
            "density": round(len(kept) / max(1, len(nodes)), 2),
            "top_people": [{"id": n["id"], "name": n["name"], "event_count": n["event_count"]}
                           for n in nodes if not n.get("ego")][:8],
            "truncated_events": truncated_events,
            "note": "边权重=共同事件数(+双双为核心人物时+1)；同场人数上限 "
                    f"{max_people_per_event}，超出已截断",
        },
    }


# ── 版本快照：把「当时的关系网」定格下来 ──────────────────────────────
# 图谱是实时算的，事件一改就变；回忆录要能回看「写第 3 版时的圈子」，
# 所以成文时把完整图谱原样存成 JSON 文本。旧快照永不删除。

async def _next_snapshot_version(session: AsyncSession, pair_id: int) -> int:
    prev = (await session.execute(
        select(func.max(MemoirGraphSnapshot.version)).where(
            MemoirGraphSnapshot.pair_id == pair_id
        )
    )).scalar()
    return int(prev or 0) + 1


async def save_snapshot(
    session: AsyncSession,
    pair_id: int,
    *,
    doc_id: Optional[str] = None,
    note: Optional[str] = None,
) -> Dict[str, Any]:
    """把当前图谱定格成一版快照；调用方负责决定是否吞掉异常。"""
    snapshot = await build_graph(
        session, pair_id, min_weight=1, include_pending=True, ego=True
    )
    version = await _next_snapshot_version(session, pair_id)
    row = MemoirGraphSnapshot(
        id=uuid.uuid4().hex,
        pair_id=pair_id,
        doc_id=doc_id,
        version=version,
        builder_version=BUILDER_VERSION,
        graph_json=json.dumps(snapshot, ensure_ascii=False),
        node_count=len(snapshot.get("nodes") or []),
        edge_count=len(snapshot.get("edges") or []),
        event_count=int((snapshot.get("stats") or {}).get("events") or 0),
        note=(note or "")[:200],
    )
    session.add(row)
    await session.commit()
    return {
        "id": row.id,
        "version": version,
        "doc_id": doc_id,
        "node_count": row.node_count,
        "edge_count": row.edge_count,
        "event_count": row.event_count,
        "note": row.note,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def list_snapshots(session: AsyncSession, pair_id: int) -> List[Dict[str, Any]]:
    rows = (await session.execute(
        select(MemoirGraphSnapshot)
        .where(MemoirGraphSnapshot.pair_id == pair_id)
        .order_by(MemoirGraphSnapshot.version.desc())
    )).scalars().all()
    return [
        {
            "id": r.id, "version": r.version, "doc_id": r.doc_id,
            "builder_version": getattr(r, "builder_version", None),
            "node_count": r.node_count, "edge_count": r.edge_count,
            "event_count": r.event_count, "note": r.note,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


async def get_snapshot(
    session: AsyncSession, snapshot_id: str
) -> Optional[Dict[str, Any]]:
    r = (await session.execute(
        select(MemoirGraphSnapshot).where(MemoirGraphSnapshot.id == snapshot_id)
    )).scalar_one_or_none()
    if not r:
        return None
    try:
        snapshot = json.loads(r.graph_json or "{}")
    except Exception:
        snapshot = {"nodes": [], "edges": [], "stats": {}}
    return {
        "id": r.id,
        "version": r.version,
        "doc_id": r.doc_id,
        "builder_version": getattr(r, "builder_version", None),
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "note": r.note,
        "graph": snapshot,
    }
