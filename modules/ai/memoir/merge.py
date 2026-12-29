"""人物候选合并 —— 只出候选，绝不自动合并

为什么不能自动合并：
    中文场景「王老师 / 老王 / 王建国」可能是同一个人，
    而「张伟」在不同事件里往往是两个人（同名不同人）。
    按姓名+关系自动合并必错，且错了很难被发现（幽灵人物会把时间线串错）。

流程：
    find_merge_candidates()  → 人工在页面上勾选
    merge_people()           → 确认后才真正合并（可回溯：被并方 status='merged'，不删行）
"""
import re
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models.db_models import (
    MemoirEventPerson,
    MemoirPerson,
)

# 称谓后缀：判断「王老师」与「王建国」是否可能同一人时先剥掉
_TITLES = ("老师", "师傅", "阿姨", "叔叔", "伯伯", "婶", "哥", "姐", "弟", "妹", "先生", "女士", "总", "工")
_PUNCT = re.compile(r"[\s·・.,、,，.。()（）]")


def _norm(name: str) -> str:
    s = _PUNCT.sub("", (name or "").strip().lower())
    for t in _TITLES:
        if len(s) > len(t) and s.endswith(t):
            s = s[: -len(t)]
            break
    return s


def score_pair(a: MemoirPerson, b: MemoirPerson) -> Optional[Dict[str, Any]]:
    """返回 {score, reasons}；score<0.75 或没有可信理由则返回 None。"""
    reasons: List[str] = []

    a_alias = {_norm(x) for x in (a.aliases or []) if _norm(x)}
    b_alias = {_norm(x) for x in (b.aliases or []) if _norm(x)}
    a_names = a_alias | {_norm(a.name)}
    b_names = b_alias | {_norm(b.name)}

    if a_names & b_names:
        reasons.append("姓名/别名完全相同")
        return {"score": 1.0, "reasons": reasons}

    # 一个名字包含另一个（「王建国」vs「建国」，长度 ≥2 才算）
    for x in a_names:
        for y in b_names:
            if len(x) >= 2 and len(y) >= 2 and (x in y or y in x):
                reasons.append(f"名字包含：{x} ⊂ {y}")

    ratio = max(
        (SequenceMatcher(None, x, y).ratio() for x in a_names for y in b_names),
        default=0.0,
    )
    if ratio >= 0.75:
        reasons.append(f"字面相似度 {ratio:.2f}")

    if a.relation and b.relation and a.relation == b.relation:
        reasons.append(f"关系相同：{a.relation}")

    if not reasons:
        return None
    # 有包含关系或高相似度才算候选；"仅关系相同"不给候选（同类关系的人太多）
    if ratio < 0.75 and not any(r.startswith("名字包含") for r in reasons):
        return None
    if a.relation and b.relation and a.relation == b.relation:
        ratio = min(1.0, ratio + 0.05)
    return {"score": round(ratio, 3), "reasons": reasons}


async def find_merge_candidates(
    session: AsyncSession,
    pair_id: int,
    *,
    threshold: float = 0.75,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    people = (await session.execute(
        select(MemoirPerson).where(
            MemoirPerson.pair_id == pair_id,
            MemoirPerson.status != "merged",
        )
    )).scalars().all()

    out: List[Dict[str, Any]] = []
    for i, a in enumerate(people):
        for b in people[i + 1:]:
            s = score_pair(a, b)
            if not s or s["score"] < threshold:
                continue
            out.append({
                "keep": {"id": a.id, "name": a.name, "relation": a.relation, "aliases": a.aliases or []},
                "drop": {"id": b.id, "name": b.name, "relation": b.relation, "aliases": b.aliases or []},
                "score": s["score"],
                "reasons": s["reasons"],
            })
    out.sort(key=lambda x: -x["score"])
    return out[:limit]


async def merge_people(session: AsyncSession, keep_id: str, drop_id: str) -> Dict[str, Any]:
    """人工确认后的真合并。被并方保留行（status='merged'），可回溯、可撤销。"""
    if keep_id == drop_id:
        raise ValueError("keep_id 与 drop_id 不能相同")

    keep = (await session.execute(
        select(MemoirPerson).where(MemoirPerson.id == keep_id)
    )).scalar_one_or_none()
    drop = (await session.execute(
        select(MemoirPerson).where(MemoirPerson.id == drop_id)
    )).scalar_one_or_none()
    if not keep or not drop:
        raise ValueError("人物不存在")
    if keep.pair_id != drop.pair_id:
        raise ValueError("不同 pair 的人物不允许合并（隔离边界）")

    # 1. 关联表：keep 已有该事件则删 drop 行，否则改挂到 keep
    keep_events = {
        r[0]: r[1] for r in (await session.execute(
            select(MemoirEventPerson.event_id, MemoirEventPerson.is_primary)
            .where(MemoirEventPerson.person_id == keep_id)
        )).all()
    }
    moved = skipped = 0
    for event_id, is_primary in (await session.execute(
        select(MemoirEventPerson.event_id, MemoirEventPerson.is_primary)
        .where(MemoirEventPerson.person_id == drop_id)
    )).all():
        if event_id in keep_events:
            row = (await session.execute(
                select(MemoirEventPerson).where(
                    MemoirEventPerson.event_id == event_id,
                    MemoirEventPerson.person_id == drop_id,
                )
            )).scalar_one_or_none()
            # 🔴 主键冲突（同事件既有 keep 又有 drop）：删 drop 行，但若 drop 是核心人物
            #    而 keep 不是，必须把 is_primary 提升过去，否则删行会丢掉主标记。
            if row:
                keep_flag = keep_events.get(event_id) or 0
                if (row.is_primary or 0) > keep_flag:
                    keep_row = (await session.execute(
                        select(MemoirEventPerson).where(
                            MemoirEventPerson.event_id == event_id,
                            MemoirEventPerson.person_id == keep_id,
                        )
                    )).scalar_one_or_none()
                    if keep_row:
                        keep_row.is_primary = row.is_primary
                        keep_events[event_id] = row.is_primary
                await session.delete(row)
            skipped += 1
        else:
            row = (await session.execute(
                select(MemoirEventPerson).where(
                    MemoirEventPerson.event_id == event_id,
                    MemoirEventPerson.person_id == drop_id,
                )
            )).scalar_one_or_none()
            row.person_id = keep_id
            moved += 1

    # 2. 别名汇总（含被并方本名）
    aliases = list(keep.aliases or [])
    for name in [drop.name, *(drop.aliases or [])]:
        if name and name not in aliases and name != keep.name:
            aliases.append(name)
    keep.aliases = aliases

    # 3. 背景信息补空，不覆盖已有内容
    if not keep.background and drop.background:
        keep.background = drop.background
    if keep.first_seen_year is None:
        keep.first_seen_year = drop.first_seen_year

    drop.status = "merged"
    await session.commit()

    return {"keep_id": keep_id, "drop_id": drop_id,
            "moved_events": moved, "merged_duplicate_events": skipped,
            "aliases": aliases}


# ── 事件合并 / 话题合并（2026-12-09） ──────────────────────────────────────
#
# owner：「多个事件、多个话题都要有能合并的操作」。
# 事件合并 = 把几条讲同一件事的摘要并成一条（留最全的那条），其余标 merged 不删，
# 顺带把人物关联、录音关联、节的绑定一起改挂到留下的那条上，不然绑定会指空。
# 话题合并 = 把两个话题名合成一个（闭集之外的自造话题尤其需要）。

# 各字段的合并策略不一样，不能一把「留最长」扫过去（2026-12-09 实测踩到）：
#   同一个故事常被切成两条事件，各有一段**独有**正文 ——
#   「考双百换学习机」两条：一条讲约定和考分，一条讲"学习机名字比游戏机听着好多了"。
#   只留最长那条 = 把另一条的细节删掉，合并就变成了丢内容。
_JOIN_FIELDS = ("content", "original_quote")            # 互不包含就拼接，都留下
_LONGEST_FIELDS = ("summary",)                          # 摘要要短，留最全的那条
_FILL_FIELDS = ("emotion", "story_title", "chapter")    # 单词型标签，keep 空才补
_TIME_FIELDS = ("year_start", "year_end", "month_start", "time_label", "time_raw",
                "time_precision", "time_source", "time_confidence", "kind", "topic")


def _join_text(a: str, b: str) -> str:
    """两段正文互不包含就拼接（去重），否则留长的。"""
    a, b = (a or "").strip(), (b or "").strip()
    if not a:
        return b
    if not b or b in a:
        return a
    if a in b:
        return b
    return a + "\n\n" + b



async def merge_events(session: AsyncSession, keep_id: str, drop_ids: List[str]) -> Dict[str, Any]:
    """人工确认后的事件合并：keep 留下，drop 标 merged（可回溯），关联与绑定改挂。"""
    from core.models.db_models import MemoirEvent, MemoirEventRecording

    drop_ids = [x for x in (drop_ids or []) if x and x != keep_id]
    if not drop_ids:
        raise ValueError("至少要挑一条要并进来的事件")
    keep = (await session.execute(select(MemoirEvent).where(MemoirEvent.id == keep_id))).scalar_one_or_none()
    drops = (await session.execute(select(MemoirEvent).where(MemoirEvent.id.in_(drop_ids)))).scalars().all()
    if not keep or not drops:
        raise ValueError("事件不存在")
    if any(d.pair_id != keep.pair_id for d in drops):
        raise ValueError("不同 pair 的事件不允许合并（隔离边界）")

    filled = []
    person_moved = rec_moved = 0
    for d in drops:
        # 正文：拼接去重，两条的细节都留下
        for f in _JOIN_FIELDS:
            kv, dv = getattr(keep, f) or "", getattr(d, f) or ""
            if dv and dv not in kv:
                setattr(keep, f, _join_text(kv, dv))
                filled.append(f)
        # 摘要：留最全的那条
        for f in _LONGEST_FIELDS:
            kv, dv = getattr(keep, f), getattr(d, f)
            if dv and (not kv or len(str(dv)) > len(str(kv))):
                setattr(keep, f, dv)
                filled.append(f)
        # 标签/时间：keep 空才补，不覆盖已有判断
        for f in _FILL_FIELDS + _TIME_FIELDS:
            if getattr(keep, f) in (None, "") and getattr(d, f) not in (None, ""):
                setattr(keep, f, getattr(d, f))
                filled.append(f)
        # 原文位置：取更早的那个（合并后这一条从更早的位置起）
        if isinstance(getattr(d, "quote_offset", None), int):
            if not isinstance(getattr(keep, "quote_offset", None), int) \
                    or d.quote_offset < keep.quote_offset:
                keep.quote_offset = d.quote_offset
                filled.append("quote_offset")
        # 人物关联：keep 已有这人就删 drop 行，否则改挂
        keep_people = {r[0] for r in (await session.execute(
            select(MemoirEventPerson.person_id).where(MemoirEventPerson.event_id == keep_id))).all()}
        for row in (await session.execute(
                select(MemoirEventPerson).where(MemoirEventPerson.event_id == d.id))).scalars().all():
            if row.person_id in keep_people:
                await session.delete(row)
            else:
                await session.delete(row)
                session.add(MemoirEventPerson(event_id=keep_id, person_id=row.person_id,
                                              is_primary=row.is_primary or 0))
                person_moved += 1
        # 录音关联：同理，主键 (event_id, recording_id)
        keep_recs = {r[0] for r in (await session.execute(
            select(MemoirEventRecording.recording_id).where(MemoirEventRecording.event_id == keep_id))).all()}
        for rr in (await session.execute(
                select(MemoirEventRecording).where(MemoirEventRecording.event_id == d.id))).scalars().all():
            rid = rr.recording_id
            await session.delete(rr)
            if rid not in keep_recs:
                session.add(MemoirEventRecording(event_id=keep_id, recording_id=rid))
                rec_moved += 1
        d.status = "merged"
        d.updated_at = datetime.utcnow()

    await session.commit()

    # 节的绑定表（section_events.json）里指向 drop 的 id 全改成 keep
    rebound = 0
    try:
        from . import section_bind

        data = section_bind.load_bindings()
        secs = data.get("sections") or {}
        for rec in secs.values():
            for key in ("bound",):
                lst = rec.get(key) or []
                if any(x in drop_ids for x in lst):
                    seen = []
                    for x in lst:
                        v = keep_id if x in drop_ids else x
                        if v not in seen:
                            seen.append(v)
                    rec[key] = seen
                    rebound += 1
            for cand in rec.get("candidates") or []:
                if cand.get("event_id") in drop_ids:
                    cand["event_id"] = keep_id
        if rebound:
            section_bind.save_bindings(data)
    except Exception:  # 绑定表坏了不该阻止合并本身
        pass

    return {"keep_id": keep_id, "dropped": drop_ids, "merged": len(drops),
            "filled_fields": sorted(set(filled)), "people_moved": person_moved,
            "recordings_moved": rec_moved, "bindings_rebound": rebound}


async def merge_topics(session: AsyncSession, pair_id: int, old: str, new: str) -> Dict[str, Any]:
    """把话题 old 整批改成 new（自造话题、或闭集里两个意思重复的）。"""
    from sqlalchemy import func, update

    from core.models.db_models import MemoirEvent

    old, new = (old or "").strip(), (new or "").strip()
    if not old or not new or old == new:
        raise ValueError("要合并的两个话题不能为空、也不能相同")
    res = await session.execute(
        update(MemoirEvent)
        .where(MemoirEvent.pair_id == pair_id, MemoirEvent.topic == old)
        .values(topic=new))
    await session.commit()
    left = (await session.execute(
        select(func.count()).select_from(MemoirEvent)
        .where(MemoirEvent.pair_id == pair_id, MemoirEvent.topic == old))).scalar()
    return {"old": old, "new": new, "moved": int(res.rowcount or 0), "left": int(left or 0)}


def merge_sections(pair_id: int, keep_sid: str, drop_sids: List[str],
                   keep_title: str = "", drop_titles: List[str] = None) -> Dict[str, Any]:
    """节合并：把同章内的若干节物理并入 keep 节（2026-12-09）。

    🔴 sid 是「按当前下标实时生成」的槽位号，物理删节后后面的节会顶上来。
       光凭 sid 定位，重复提交同一请求会把「顶上来的下一节」误并掉。
       所以接口带标题做双校验：sid 定位到的节标题必须与传入标题一致，
       否则说明结构已经变了，直接 422 让用户刷新——这是幂等的保证。
    """
    from . import chapter_lock, section_bind

    tree = section_bind.structure()
    chapters_tree = tree.get("chapters") or []

    def _locate(sid: str):
        """按 sid 定位 (章序号, 节)；找不到返回 (None, None)。"""
        for ch in chapters_tree:
            for grp in ch.get("groups") or []:
                for sec in grp.get("sections") or []:
                    if sec.get("sid") == sid:
                        return ch.get("ci"), sec
        return None, None

    keep_ci, keep = _locate(keep_sid)
    if keep is None:
        raise ValueError(f"找不到要保留的节 {keep_sid}")
    if keep_title and keep.get("title") != keep_title:
        raise ValueError(f"要保留的节 {keep_sid} 已从「{keep_title}」变成「{keep.get('title')}」，请刷新后重试")

    drop_sids = list(drop_sids or [])
    if not drop_sids:
        raise ValueError("至少要挑一节并入 keep 节")
    if any(s == keep_sid for s in drop_sids):
        raise ValueError("要并入的节不能是 keep 节本身")

    drop_titles = list(drop_titles or [])
    drops = []
    seen_sid = set()
    for i, sid in enumerate(drop_sids):
        if sid in seen_sid:
            continue                         # 同一个 sid 重复传入，只并一次
        seen_sid.add(sid)
        ci, sec = _locate(sid)
        if sec is None:
            raise ValueError(f"找不到要并入的节 {sid}")
        if ci != keep_ci:
            raise ValueError(f"节 {sid} 与 {keep_sid} 不在同一章，不能合并")
        want_title = drop_titles[i] if i < len(drop_titles) else None
        if want_title and sec.get("title") != want_title:
            raise ValueError(f"节 {sid} 已从「{want_title}」变成「{sec.get('title')}」，请刷新后重试")
        drops.append(sec)
    if not drops:
        raise ValueError("至少要挑一节并入 keep 节")

    # 冻结章的节不许参与合并（改 keep 的正文 ＝ 改冻结章正文；并走 drop ＝ 删冻结章的节）
    chapter_lock.guard_sections([keep.get("title")] + [d.get("title") for d in drops])

    # 正文：keep 在前，按 drop_sids 给定顺序逐节拼接去重
    joined = keep.get("text") or ""
    for d in drops:
        joined = _join_text(joined, d.get("text") or "")

    # 绑定：bound 并集去重保序；candidates 按 event_id 去重，留首次出现的记录
    bindings = section_bind.load_bindings()
    secs = bindings.get("sections") or {}
    bindings["sections"] = secs
    keep_rec = secs.get(keep.get("title")) or {}

    bound: List[Any] = []
    for eid in keep_rec.get("bound") or []:
        if eid not in bound:
            bound.append(eid)
    candidates: List[Any] = []
    seen_eid = set()

    def _take_candidates(items):
        for c in items or []:
            eid = c.get("event_id") if isinstance(c, dict) else None
            if eid is None or eid in seen_eid:
                continue
            seen_eid.add(eid)
            candidates.append(c)

    _take_candidates(keep_rec.get("candidates"))
    confirmed = bool(keep_rec.get("confirmed"))
    for d in drops:
        rec = secs.get(d.get("title")) or {}
        for eid in rec.get("bound") or []:
            if eid not in bound:
                bound.append(eid)
        _take_candidates(rec.get("candidates"))
        confirmed = confirmed or bool(rec.get("confirmed"))
    keep_rec["bound"] = bound
    keep_rec["candidates"] = candidates
    keep_rec["confirmed"] = confirmed
    secs[keep.get("title")] = keep_rec
    for d in drops:
        if d.get("title") != keep.get("title"):   # 同标题共用一条记录时别把合并结果删掉
            secs.pop(d.get("title"), None)

    # 还原成 book.json 的三维数组：keep 换正文，drop 物理删除
    drop_id_set = {d["sid"] for d in drops}
    chapters = []
    for ch in chapters_tree:
        groups = []
        for grp in ch.get("groups") or []:
            rows = []
            for sec in grp.get("sections") or []:
                sid = sec.get("sid")
                if sid == keep_sid:
                    body = joined
                elif sid in drop_id_set:
                    continue
                else:
                    body = sec.get("text") or ""
                rows.append([sec.get("title"), body])
            groups.append([grp.get("title"), rows])
        chapters.append([ch.get("title"), groups])

    section_bind.save_structure(chapters, None)   # book.json（自动 .bak）
    section_bind.save_bindings(bindings)          # section_events.json（自动 .bak）

    return {
        "keep_sid": keep_sid,
        "keep_title": keep.get("title"),
        "dropped": [{"sid": d["sid"], "title": d.get("title")} for d in drops],
        "joined_chars": len(joined),
        "bindings_merged": len(bound),            # 合并后 keep 节上的事件绑定总数
    }
