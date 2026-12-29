package com.yishu.memoir.memory

import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import androidx.recyclerview.widget.RecyclerView
import com.yishu.memoir.databinding.ItemOutlineChapterRowBinding
import com.yishu.memoir.databinding.ItemOutlineEventRowBinding
import com.yishu.memoir.databinding.ItemOutlineSectionRowBinding
import com.yishu.memoir.net.MemoirEvent
import com.yishu.memoir.net.Outline
import com.yishu.memoir.net.OutlineChapter
import com.yishu.memoir.net.OutlinePiece

/**
 * 回忆录结构树（2026-11-30 加「节」这一层）。
 *
 * 🔴 owner 这一轮的原话：
 *   「结构设计很不满意，分类太粗。同一个话题应该合并，同一类话题应该相邻。
 *     作为回忆录，它的结构是有一般的固定格式或常见排布的。」
 *
 * 于是树变成三层，和后端 suggest() 的口径一致：
 *
 *     第 1 章 童年                      8 节 · 53 件    ← 人生阶段，按固定人生顺序
 *       ▍家与亲人                       8 件           ← 话题簇（同一话题合并）
 *         ≡ 我出生的时候 …
 *         ≡ 父母 …
 *       ▍上学读书                       9 件           ← 同类相邻（按话题闭集顺序）
 *         ≡ 童年的好朋友 …
 *       ▍玩的事情（一）                 10 件
 *       …
 *
 * 拖动规则（保持和上一版一致，只是事件多了「节」这个归属）：
 *   - 拖章头 → 整章（含所有节和事件）一起搬
 *   - 拖事件 → 换节 / 换章 / 换序，归属由它上面最近的「节头 + 章头」决定
 *   - 节本身不拖：把节拖乱，话题就不相邻了
 */
object OutlinePieces {
    /** 一节最多收多少件，超了顺着切（一）（二）。与后端 outline.SECTION_MAX 对齐。
     *  🔴 2026-11-30：口径从 10 改成 30 —— 节 = 话题，一个话题就该是一节；
     *     写不下是成文那边的事（后端 plan_segments 会自己分段），不是拆目录的理由。 */
    const val PER = 30

    private const val CN = "一二三四五六七八九十"

    fun cn(n: Int): String = if (n in 1..CN.length) CN[n - 1].toString() else n.toString()

    fun titleOf(ids: List<String>, events: Map<String, MemoirEvent>): String {
        val head = ids.firstOrNull()?.let { events[it] } ?: return ""
        var t = head.summary.trim()
        if (t.length > 14) t = t.take(14) + "…"
        return t
    }

    /** 一节的内容 → 若干 piece 在 rebuildSections 里统一拼装（要跨节编号） */

    /**
     * 按「节」重建 pieces。
     * @param sections 顺序即最终顺序；节名空白的叫「待归类」
     */
    fun rebuildSections(
        sections: List<Section>,
        events: Map<String, MemoirEvent>,
    ): MutableList<OutlinePiece> {
        val out = ArrayList<OutlinePiece>()
        sections.forEach { sec ->
            val ids = sec.ids.filter { it.isNotBlank() }
            if (ids.isEmpty()) return@forEach      // 空节不落库，省得保存出一堆空壳
            val name = sec.title.trim().ifBlank { "待归类" }
            val chunks = ids.chunked(PER)
            chunks.forEachIndexed { k, chunk ->
                val title = if (chunks.size == 1) name else "$name（${cn(k + 1)}）"
                out.add(
                    OutlinePiece(
                        id = "p${out.size + 1}",
                        title = title,
                        eventIds = chunk.toMutableList(),
                        wordCount = (chunk.size * 400).coerceIn(800, 4000),
                        note = "",
                        topic = sec.topic.ifBlank { name },
                    )
                )
            }
        }
        return out
    }

    /** 兼容旧调用：把一整串 id 当成一节（章被删、事件挪章时用） */
    fun rebuild(
        ids: List<String>,
        events: Map<String, MemoirEvent>,
        title: String = "待归类",
        topic: String = "",
    ): MutableList<OutlinePiece> =
        rebuildSections(listOf(Section(title, topic, ids)), events)

    /** 一节：名字 + 话题 + 里面的件 */
    data class Section(val title: String, val topic: String, val ids: List<String>)
}

class OutlineTreeAdapter(
    private val events: Map<String, MemoirEvent>,
    private val onRenameChapter: (ci: Int) -> Unit,
    private val onDeleteChapter: (ci: Int) -> Unit,
    private val onRenameSection: (ci: Int, pj: Int) -> Unit = { _, _ -> },
) : RecyclerView.Adapter<RecyclerView.ViewHolder>() {

    sealed class Row {
        /** 章头，ci = 源结构里的章下标 */
        data class Head(val ci: Int) : Row()

        /** 节头（话题簇），pj = 源结构里这一节的下标 */
        data class Sec(val ci: Int, val pj: Int) : Row()

        /** 事件行；id 是唯一标识，拖动后位置变了但引用不变 */
        data class Ev(val ci: Int, val pj: Int, val eventId: String) : Row()
    }

    private companion object {
        const val TYPE_HEAD = 0
        const val TYPE_SEC = 1
        const val TYPE_EV = 2
    }

    val rows = mutableListOf<Row>()
    private var src: Outline? = null

    fun submit(o: Outline?) {
        src = o
        rows.clear()
        o?.chapters?.forEachIndexed { ci, ch ->
            rows.add(Row.Head(ci))
            ch.pieces.forEachIndexed { pj, p ->
                rows.add(Row.Sec(ci, pj))
                p.eventIds.forEach { id -> rows.add(Row.Ev(ci, pj, id)) }
            }
        }
        notifyDataSetChanged()
    }

    /** 章 → 这一章当前收了多少件事 */
    fun countOf(headPos: Int): Int {
        val block = chapterBlock(headPos)
        var n = 0
        for (i in block.first + 1..block.last) if (rows[i] is Row.Ev) n++
        return n
    }

    /** 章 → 这一章现在有几节（只数非空的） */
    fun sectionsOf(headPos: Int): Int {
        val block = chapterBlock(headPos)
        var n = 0
        for (i in block.first + 1..block.last) {
            if (rows[i] is Row.Sec && sectionBlock(i).count() > 1) n++
        }
        return n
    }

    // ── 位置换算 ────────────────────────────────────────────────

    fun headAtOrAbove(pos: Int): Int {
        var i = pos.coerceAtMost(rows.size - 1)
        while (i >= 0) {
            if (rows[i] is Row.Head) return i
            i--
        }
        return -1
    }

    fun secAtOrAbove(pos: Int): Int {
        var i = pos.coerceAtMost(rows.size - 1)
        while (i >= 0) {
            if (rows[i] is Row.Sec) return i
            if (rows[i] is Row.Head) return -1   // 到章头就停：事件直接挂在章下 = 待归类
            i--
        }
        return -1
    }

    /** 章块：章头 + 它下面所有节头与事件，直到下一个章头 */
    fun chapterBlock(headPos: Int): IntRange {
        if (headPos < 0 || headPos >= rows.size) return IntRange.EMPTY
        var end = headPos
        var i = headPos + 1
        while (i < rows.size && rows[i] !is Row.Head) {
            end = i
            i++
        }
        return headPos..end
    }

    /** 节块：节头 + 它下面的事件，直到下一个节头或章头 */
    fun sectionBlock(secPos: Int): IntRange {
        if (secPos < 0 || secPos >= rows.size) return IntRange.EMPTY
        var end = secPos
        var i = secPos + 1
        while (i < rows.size && rows[i] is Row.Ev) {
            end = i
            i++
        }
        return secPos..end
    }

    fun prevBlock(headPos: Int): IntRange? {
        if (headPos <= 0) return null
        val p = headAtOrAbove(headPos - 1)
        return if (p < 0) null else chapterBlock(p)
    }

    fun nextBlock(block: IntRange): IntRange? {
        val s = block.last + 1
        if (s >= rows.size) return null
        return chapterBlock(s)
    }

    /**
     * 交换两个前后相邻的章块。逐条 notifyItemMoved（ItemTouchHelper 只认这个）：
     * 每步都从「前排块的头部」搬到「后排块的尾部」，数据与动画始终一致。
     */
    fun swapBlocks(front: IntRange, back: IntRange) {
        if (front.isEmpty() || back.isEmpty()) return
        if (front.last >= back.first) return
        repeat(front.count()) {
            val from = front.first
            val item = rows.removeAt(from)
            rows.add(back.last, item)
            notifyItemMoved(from, back.last)
        }
    }

    fun moveRow(from: Int, to: Int): Boolean {
        if (from !in rows.indices || to !in rows.indices || from == to) return false
        val item = rows.removeAt(from)
        rows.add(to, item)
        notifyItemMoved(from, to)
        return true
    }

    // ── 结构还原 ────────────────────────────────────────────────

    /**
     * 按当前拖动结果重建结构。
     *
     * 事件归属 = 它上面最近的「节头」；节头属于它上面最近的「章头」。
     * 拖动后事件可能落到章头下面、还没进任何节 —— 那些归到「待归类」一节，
     * 不会丢，也不会把别的话题搅乱。
     */
    fun current(): Outline? {
        val s = src ?: return null

        // 章序（按章头出现顺序）
        val chapOrder = ArrayList<Int>()
        // (章 → 节序) 与 (章, 节名) → 事件
        val secOrder = LinkedHashMap<Int, MutableList<String>>()          // ci -> [节名...]
        val secTopic = HashMap<Pair<Int, String>, String>()               // (ci,节名) -> 话题
        val bucket = LinkedHashMap<Pair<Int, String>, MutableList<String>>() // (ci,节名) -> ids

        var ci = -1
        var secKey = ""
        rows.forEach { r ->
            when (r) {
                is Row.Head -> {
                    if (!chapOrder.contains(r.ci)) chapOrder.add(r.ci)
                    ci = r.ci
                    secKey = ""                    // 章头之后、节头之前：待归类
                }
                is Row.Sec -> {
                    if (ci < 0) { ci = r.ci; if (!chapOrder.contains(ci)) chapOrder.add(ci) }
                    // 节名取源结构里的标题；同名节自动合并（它们本来就是同一个话题）
                    val t = s.chapters.getOrNull(r.ci)?.pieces?.getOrNull(r.pj)?.title.orEmpty()
                    secKey = t
                    val key = r.ci to t
                    if (!secOrder.getOrPut(r.ci) { mutableListOf() }.contains(t)) {
                        secOrder[r.ci]?.add(t)
                        secTopic[key] = s.chapters.getOrNull(r.ci)?.pieces?.getOrNull(r.pj)?.topic.orEmpty()
                    }
                    bucket.getOrPut(key) { mutableListOf() }
                }
                is Row.Ev -> {
                    if (ci < 0) { ci = r.ci; if (!chapOrder.contains(ci)) chapOrder.add(ci) }
                    val key = ci to secKey
                    bucket.getOrPut(key) { mutableListOf() }.add(r.eventId)
                }
            }
        }

        val chapters = ArrayList<OutlineChapter>(chapOrder.size)
        chapOrder.forEach { c ->
            val old = s.chapters.getOrNull(c) ?: return@forEach
            val names = secOrder[c].orEmpty()
            val sections = names.map { n ->
                val key = c to n
                OutlinePieces.Section(
                    title = n,
                    topic = secTopic[key].orEmpty(),
                    ids = bucket[key].orEmpty(),
                )
            }
            chapters.add(
                OutlineChapter(
                    old.id, old.title, old.groupKey,
                    OutlinePieces.rebuildSections(sections, events),
                )
            )
        }

        return Outline(
            title = s.title,
            chapters = chapters,
            chapterCount = chapters.size,
            pieceCount = chapters.sumOf { it.pieces.size },
            eventCount = chapters.sumOf { it.eventCount() },
            hint = s.hint,
            order = s.order,
        )
    }

    // ── 绑定 ────────────────────────────────────────────────────

    override fun getItemViewType(position: Int): Int = when (rows[position]) {
        is Row.Head -> TYPE_HEAD
        is Row.Sec -> TYPE_SEC
        is Row.Ev -> TYPE_EV
    }

    override fun getItemCount(): Int = rows.size

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): RecyclerView.ViewHolder {
        val inf = LayoutInflater.from(parent.context)
        return when (viewType) {
            TYPE_HEAD -> HeadVH(ItemOutlineChapterRowBinding.inflate(inf, parent, false))
            TYPE_SEC -> SecVH(ItemOutlineSectionRowBinding.inflate(inf, parent, false))
            else -> EvVH(ItemOutlineEventRowBinding.inflate(inf, parent, false))
        }
    }

    override fun onBindViewHolder(holder: RecyclerView.ViewHolder, position: Int) {
        val o = src ?: return
        when (val r = rows[position]) {
            is Row.Head -> {
                val ch = o.chapters.getOrNull(r.ci) ?: return
                var ordinal = 0
                for (i in 0..position) if (rows[i] is Row.Head) ordinal++
                (holder as HeadVH).bind(r.ci, ordinal, ch.title, sectionsOf(position), countOf(position))
            }
            is Row.Sec -> {
                val p = o.chapters.getOrNull(r.ci)?.pieces?.getOrNull(r.pj) ?: return
                val n = sectionBlock(position).count() - 1
                (holder as SecVH).bind(r.ci, r.pj, p.title, n)
            }
            is Row.Ev -> {
                val e = events[r.eventId]
                val evOrdinal = run {
                    val h = secAtOrAbove(position)
                    var n = 0
                    for (i in (h + 1)..position) if (rows[i] is Row.Ev) n++
                    n
                }
                (holder as EvVH).bind(evOrdinal, e)
            }
        }
    }

    inner class HeadVH(private val b: ItemOutlineChapterRowBinding) :
        RecyclerView.ViewHolder(b.root) {
        fun bind(ci: Int, ordinal: Int, title: String, sections: Int, events: Int) {
            b.tvChapterTitle.text = "第 $ordinal 章　${title.ifBlank { "未命名" }}"
            b.tvChapterMeta.text = when {
                events == 0 -> "这一章还没有事件——把下面的事件拖进来"
                sections > 0 -> "$sections 节 · $events 件"
                else -> "$events 件事"
            }
            b.btnChRename.setOnClickListener { onRenameChapter(ci) }
            b.btnChDel.setOnClickListener { onDeleteChapter(ci) }
            b.root.setOnLongClickListener { v: View ->
                v.performHapticFeedback(android.view.HapticFeedbackConstants.LONG_PRESS)
                false   // 交给 ItemTouchHelper 起拖
            }
        }
    }

    inner class SecVH(private val b: ItemOutlineSectionRowBinding) :
        RecyclerView.ViewHolder(b.root) {
        fun bind(ci: Int, pj: Int, title: String, n: Int) {
            b.tvSecTitle.text = title.ifBlank { "待归类" }
            b.tvSecCount.text = if (n <= 0) "空着" else "$n 件"
            b.root.setOnClickListener { onRenameSection(ci, pj) }
        }
    }

    inner class EvVH(private val b: ItemOutlineEventRowBinding) :
        RecyclerView.ViewHolder(b.root) {
        fun bind(ordinal: Int, e: MemoirEvent?) {
            b.tvEvSummary.text = e?.summary?.ifBlank { "（这件事没有摘要）" } ?: "（正在读取这件事…）"
            val meta = buildString {
                append(ordinal).append(". ")
                val t = e?.timeDisplay?.ifBlank { e.timeLabel }.orEmpty()
                if (t.isNotBlank()) append(t)
                val tp = e?.topic.orEmpty()
                if (tp.isNotBlank()) {
                    if (isNotEmpty()) append(" · ")
                    append(tp)
                }
                if (e != null && e.isPending) append(" · 待确认")
            }
            b.tvEvMeta.text = meta
            b.root.setOnLongClickListener { v: View ->
                v.performHapticFeedback(android.view.HapticFeedbackConstants.LONG_PRESS)
                false
            }
        }
    }
}
