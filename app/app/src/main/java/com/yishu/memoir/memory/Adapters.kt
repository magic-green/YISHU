package com.yishu.memoir.memory

import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.TextView
import androidx.core.content.ContextCompat
import androidx.recyclerview.widget.RecyclerView
import com.yishu.memoir.R
import com.yishu.memoir.databinding.ItemEventBinding
import com.yishu.memoir.databinding.ItemYearHeaderBinding
import com.yishu.memoir.net.MemoirEvent

/**
 * 时间线列表：年份头 + 事件卡片两种行。
 * 卡片默认只显示摘要，点一下才去后端拉正文与原话（列表接口不带正文）。
 *
 * 纠错/确认/作废三个动作只在展开态出现，且回调为空时整行隐藏
 * （人物详情页只读，不需要动手改）。
 */
class EventAdapter(
    private val onRequestExpand: (MemoirEvent) -> Unit,
    private val onEdit: ((MemoirEvent) -> Unit)? = null,
    private val onStatus: ((MemoirEvent, String) -> Unit)? = null,
) : RecyclerView.Adapter<RecyclerView.ViewHolder>() {

    sealed class Row {
        data class Year(val label: String) : Row()
        data class Event(val event: MemoirEvent) : Row()
    }

    private val rows = mutableListOf<Row>()
    private val expanded = mutableSetOf<String>()
    private val details = mutableMapOf<String, MemoirEvent>()

    companion object {
        private const val T_YEAR = 0
        private const val T_EVENT = 1
    }

    /** 原始数据留一份：本地改单条状态时不用整页重拉 */
    private var sourceEvents: List<MemoirEvent> = emptyList()

    fun submit(events: List<MemoirEvent>) {
        sourceEvents = events
        val ids = events.map { it.id }.toSet()
        rows.clear()
        // 保留仍然存在的展开状态：改完一条/下拉刷新后，正在读的那张卡不该自己合上
        expanded.retainAll(ids)
        details.keys.retainAll(ids)

        // 按年份分组；年份为空的归到末尾「记不清年份」
        val byYear = events.groupBy { it.yearStart }
        byYear.keys.filterNotNull().sorted().forEach { y ->
            rows.add(Row.Year("${y} 年"))
            byYear[y]!!.forEach { rows.add(Row.Event(it)) }
        }
        byYear[null]?.let { unknown ->
            rows.add(Row.Year("记不清年份"))
            unknown.forEach { rows.add(Row.Event(it)) }
        }
        notifyDataSetChanged()
    }

    /**
     * 本地改一条的状态，不等服务器回话。
     *
     * 2026-12-02：操作确认现在走 OpQueue，点了之后请求还在路上。
     * 如果界面不动，人会以为没点上，再点一遍——那才是真的半天不动。
     * 所以点完立刻按本地状态重排，服务器那边由队列慢慢送。
     */
    fun patchStatus(id: String, status: String) {
        val i = sourceEvents.indexOfFirst { it.id == id }
        if (i < 0) return
        val next = sourceEvents.toMutableList()
        if (status == "archived") next.removeAt(i) else next[i] = next[i].copy(status = status)
        submit(next)
    }

    /** 详情拉回来后在原位展开 */
    fun expandWith(detail: MemoirEvent) {
        val idx = rows.indexOfFirst { it is Row.Event && it.event.id == detail.id }
        if (idx < 0) return
        details[detail.id] = detail
        expanded.add(detail.id)
        notifyItemChanged(idx)
    }

    fun isEmpty(): Boolean = rows.isEmpty()

    override fun getItemViewType(position: Int): Int =
        if (rows[position] is Row.Year) T_YEAR else T_EVENT

    override fun getItemCount(): Int = rows.size

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): RecyclerView.ViewHolder {
        val inf = LayoutInflater.from(parent.context)
        return if (viewType == T_YEAR) {
            YearHolder(ItemYearHeaderBinding.inflate(inf, parent, false))
        } else {
            EventHolder(ItemEventBinding.inflate(inf, parent, false))
        }
    }

    override fun onBindViewHolder(holder: RecyclerView.ViewHolder, position: Int) {
        when (val row = rows[position]) {
            is Row.Year -> (holder as YearHolder).bind(row.label)
            is Row.Event -> (holder as EventHolder).bind(row.event)
        }
    }

    private class YearHolder(val b: ItemYearHeaderBinding) : RecyclerView.ViewHolder(b.root) {
        fun bind(label: String) {
            // 布局根元素本身就是那个 TextView（带 id 的根不会单独生成绑定字段）
            b.root.text = label
        }
    }

    private inner class EventHolder(val b: ItemEventBinding) : RecyclerView.ViewHolder(b.root) {
        fun bind(e: MemoirEvent) {
            val isOpen = expanded.contains(e.id)
            val full = details[e.id]
            val ctx = b.root.context

            b.tvTimeLabel.text = e.timeLabel.ifBlank { "—" }
            b.tvTimeLabel.visibility =
                if (e.timeLabel.isBlank()) View.GONE else View.VISIBLE
            b.tvSummary.text = e.summary

            // 状态标签：机器抽出来待确认的要看得出「还没认」，作废的也要留痕
            when {
                e.isPending -> {
                    b.tvStatusChip.visibility = View.VISIBLE
                    b.tvStatusChip.text = "待确认"
                    b.tvStatusChip.setTextColor(ContextCompat.getColor(ctx, R.color.warning))
                }
                e.isArchived -> {
                    b.tvStatusChip.visibility = View.VISIBLE
                    b.tvStatusChip.text = "已作废"
                    b.tvStatusChip.setTextColor(ContextCompat.getColor(ctx, R.color.warm_red))
                }
                else -> b.tvStatusChip.visibility = View.GONE
            }

            val body = (full?.content ?: e.content).trim()
            b.tvContent.text = body
            b.tvContent.visibility = if (isOpen && body.isNotBlank()) View.VISIBLE else View.GONE

            val quote = (full?.originalQuote ?: e.originalQuote).trim()
            b.tvQuote.text = "「$quote」"
            b.tvQuote.visibility = if (isOpen && quote.isNotBlank()) View.VISIBLE else View.GONE

            val names = (full?.people ?: e.people).distinct()
            if (isOpen && names.isNotEmpty()) {
                b.tvPeople.text = "同场人：" + names.joinToString("、")
                b.tvPeople.visibility = View.VISIBLE
            } else {
                b.tvPeople.visibility = View.GONE
            }

            // 展开态才给操作：折叠时保持轻量的「一句话」阅读感，也避免误触
            val canAct = isOpen && (onEdit != null || onStatus != null)
            b.rowActions.visibility = if (canAct) View.VISIBLE else View.GONE

            b.btnConfirm.visibility =
                if (canAct && e.isPending && onStatus != null) View.VISIBLE else View.GONE
            b.btnConfirm.setOnClickListener {
                val p = bindingAdapterPosition
                if (p != RecyclerView.NO_POSITION) onStatus?.invoke(currentEvent(p) ?: e, "confirmed")
            }

            b.btnEdit.visibility = if (canAct && onEdit != null) View.VISIBLE else View.GONE
            b.btnEdit.setOnClickListener {
                val p = bindingAdapterPosition
                if (p != RecyclerView.NO_POSITION) onEdit?.invoke(currentEvent(p) ?: e)
            }

            b.btnArchive.visibility = if (canAct && onStatus != null) View.VISIBLE else View.GONE
            if (e.isArchived) {
                // 作废过的给条回头路：老人改主意、或本来只是标错了
                b.btnArchive.text = "恢复这条"
                b.btnArchive.setTextColor(ContextCompat.getColor(ctx, R.color.success))
            } else {
                b.btnArchive.text = "这条不对"
                b.btnArchive.setTextColor(ContextCompat.getColor(ctx, R.color.warm_red))
            }
            b.btnArchive.setOnClickListener {
                val p = bindingAdapterPosition
                if (p == RecyclerView.NO_POSITION) return@setOnClickListener
                val target = currentEvent(p) ?: e
                onStatus?.invoke(target, if (target.isArchived) "confirmed" else "archived")
            }

            b.root.setOnClickListener {
                val p = bindingAdapterPosition
                if (p == RecyclerView.NO_POSITION) return@setOnClickListener
                if (isOpen) {
                    expanded.remove(e.id)
                    notifyItemChanged(p)
                } else {
                    onRequestExpand(e)   // 外部去拉详情，回来调 expandWith
                }
            }
        }

        /** 行内点按钮时用最新一行数据（submit 后 e 可能是旧对象） */
        private fun currentEvent(position: Int): MemoirEvent? =
            (rows.getOrNull(position) as? Row.Event)?.event
    }
}

/** 人物列表适配器 */
class PersonAdapter(
    private val onClick: (com.yishu.memoir.net.Person) -> Unit,
) : RecyclerView.Adapter<PersonAdapter.H>() {

    private val items = mutableListOf<com.yishu.memoir.net.Person>()

    fun submit(list: List<com.yishu.memoir.net.Person>) {
        items.clear()
        items.addAll(list)
        notifyDataSetChanged()
    }

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): H {
        val b = com.yishu.memoir.databinding.ItemPersonBinding.inflate(
            LayoutInflater.from(parent.context), parent, false
        )
        return H(b)
    }

    override fun getItemCount(): Int = items.size

    override fun onBindViewHolder(holder: H, position: Int) = holder.bind(items[position])

    inner class H(val b: com.yishu.memoir.databinding.ItemPersonBinding) :
        RecyclerView.ViewHolder(b.root) {
        fun bind(p: com.yishu.memoir.net.Person) {
            b.tvAvatar.text = p.name.take(1)
            b.tvName.text = p.name
            b.tvRelation.text = p.relation
            b.tvRelation.visibility = if (p.relation.isBlank()) View.GONE else View.VISIBLE
            b.tvBackground.text = p.background
            b.tvBackground.visibility = if (p.background.isBlank()) View.GONE else View.VISIBLE
            b.tvFirstSeen.text = when {
                p.firstSeenYear != null -> "最早出现在 ${p.firstSeenYear} 年 · ${p.eventCount} 件事"
                p.eventCount > 0 -> "出现在 ${p.eventCount} 件事里"
                else -> ""
            }
            b.tvFirstSeen.visibility =
                if (b.tvFirstSeen.text.isBlank()) View.GONE else View.VISIBLE
            b.root.setOnClickListener { onClick(p) }
        }
    }
}

/** 给 TextView 设文字的小工具（避免到处判空） */
fun TextView.setTextOrGone(text: String?) {
    this.text = text.orEmpty()
    this.visibility = if (text.isNullOrBlank()) View.GONE else View.VISIBLE
}
