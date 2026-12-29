package com.yishu.memoir.memory

import android.app.AlertDialog
import android.content.Context
import android.view.LayoutInflater
import android.view.View
import android.widget.ScrollView
import android.widget.Toast
import androidx.core.content.ContextCompat
import com.yishu.memoir.R
import com.yishu.memoir.databinding.DialogEventDetailBinding
import com.yishu.memoir.net.MemoirEvent
import com.yishu.memoir.net.OpQueue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * 事件详情弹层（2026-12-15 改版）。
 *
 * 点开一件事 = 先看明白：状态、时间、人物、经过、当时原话；
 * 再看清楚下一步：「✓ 对，就是这样」/「✎ 改一下」/「这条不对」。
 * 确认和作废先进 [OpQueue]，点完立刻有回应，网络慢也不僵住。
 */
object EventDetailDialog {

    fun show(
        ctx: Context,
        scope: CoroutineScope,
        e: MemoirEvent,
        fromCache: Boolean,
        onChanged: () -> Unit = {},
    ) {
        val b = DialogEventDetailBinding.inflate(LayoutInflater.from(ctx))
        bind(b, e, fromCache)

        val dlg = AlertDialog.Builder(ctx)
            .setTitle(shortTitle(e))
            .setView(b.root)
            .setNegativeButton("关闭", null)
            .create()

        if (e.isPending) {
            b.btnDetailConfirm.visibility = View.VISIBLE
            b.btnDetailConfirm.setOnClickListener {
                scope.launch {
                    // 先进缓冲区再走：外网慢的时候点完立刻有回应，不干等
                    OpQueue.enqueue(
                        ctx, OpQueue.KIND_EVENT_STATUS, "确认「${shortTitle(e)}」",
                        JSONObject().put("eventId", e.id).put("status", "confirmed"),
                    )
                    Toast.makeText(ctx, "已记下，马上提交", Toast.LENGTH_SHORT).show()
                    dlg.dismiss()
                    onChanged()
                    OpQueue.kick(ctx)
                }
            }
        }

        b.btnDetailEdit.setOnClickListener {
            dlg.dismiss()
            EventEditor.show(ctx, scope, e) { onChanged() }
        }

        if (e.isArchived) {
            b.btnDetailArchive.text = "恢复这条"
            b.btnDetailArchive.setTextColor(ContextCompat.getColor(ctx, R.color.success))
        } else {
            b.btnDetailArchive.text = "这条不对"
            b.btnDetailArchive.setTextColor(ContextCompat.getColor(ctx, R.color.warm_red))
        }
        b.btnDetailArchive.setOnClickListener {
            val restore = e.isArchived
            AlertDialog.Builder(ctx)
                .setTitle(if (restore) "把这条恢复回来？" else "这条不算数？")
                .setMessage(
                    if (restore) "恢复后会重新作为回忆录素材。"
                    else "作废后这条不再进回忆录素材，但不会删掉——以后还能恢复。"
                )
                .setNegativeButton("算了", null)
                .setPositiveButton(if (restore) "恢复" else "作废") { _, _ ->
                    scope.launch {
                        OpQueue.enqueue(
                            ctx, OpQueue.KIND_EVENT_STATUS,
                            (if (restore) "恢复「" else "作废「") + shortTitle(e) + "」",
                            JSONObject().put("eventId", e.id)
                                .put("status", if (restore) "confirmed" else "archived"),
                        )
                        Toast.makeText(ctx,
                            if (restore) "已记下恢复，马上提交" else "已记下作废，马上提交",
                            Toast.LENGTH_SHORT).show()
                        dlg.dismiss()
                        onChanged()
                        OpQueue.kick(ctx)
                    }
                }
                .show()
        }

        dlg.show()
        // 内容太长时别把整个屏幕撑满：超过屏幕 55% 就在弹层里滚动
        clampHeight(b.scrollDetail, ctx)
    }

    private fun bind(b: DialogEventDetailBinding, e: MemoirEvent, fromCache: Boolean) {
        val ctx = b.root.context
        val statusLabel: String
        val statusColor: Int
        when {
            e.isPending -> {
                statusLabel = "待确认"
                statusColor = R.color.warning
            }
            e.isArchived -> {
                statusLabel = "已作废"
                statusColor = R.color.text_hint
            }
            e.status == "conflict" -> {
                statusLabel = "有冲突"
                statusColor = R.color.warm_red
            }
            else -> {
                statusLabel = "已确认"
                statusColor = R.color.success
            }
        }
        b.tvDetailStatus.text = statusLabel
        b.tvDetailStatus.setTextColor(ContextCompat.getColor(ctx, statusColor))

        val story = e.timeDisplay.ifBlank { e.timeLabel }
            .ifBlank { e.yearStart?.let { "${it}年" }.orEmpty() }
        val timeParts = ArrayList<String>()
        if (story.isNotBlank()) timeParts.add("时间：$story")
        if (e.chapter.isNotBlank()) timeParts.add("人生阶段：${e.chapter}")
        if (e.topic.isNotBlank()) timeParts.add("主题：${e.topic}")
        if (e.emotion.isNotBlank()) timeParts.add("当时心情：${e.emotion}")
        if (timeParts.isEmpty()) {
            b.tvDetailTime.visibility = View.GONE
        } else {
            b.tvDetailTime.visibility = View.VISIBLE
            b.tvDetailTime.text = timeParts.joinToString("  ·  ")
        }

        if (e.people.isEmpty()) {
            b.tvDetailPeople.visibility = View.GONE
        } else {
            b.tvDetailPeople.visibility = View.VISIBLE
            b.tvDetailPeople.text = "人物：${e.people.joinToString("、")}"
        }

        if (e.place.isBlank()) {
            b.tvDetailPlace.visibility = View.GONE
        } else {
            b.tvDetailPlace.visibility = View.VISIBLE
            b.tvDetailPlace.text = "地点：${e.place}"
        }

        b.tvDetailContent.text = e.content.ifBlank { e.summary.ifBlank { "（这条还没有内容）" } }

        if (e.originalQuote.isBlank()) {
            b.tvDetailQuoteLabel.visibility = View.GONE
            b.tvDetailQuote.visibility = View.GONE
        } else {
            b.tvDetailQuoteLabel.visibility = View.VISIBLE
            b.tvDetailQuote.visibility = View.VISIBLE
            b.tvDetailQuote.text = "“${e.originalQuote}”"
        }

        val extra = StringBuilder()
        if (e.hasStory) extra.append("这段往事：${e.storyTitle}")
        if (e.storySiblings.isNotEmpty()) {
            if (extra.isNotEmpty()) extra.append("\n")
            extra.append("这段往事还有 ${e.storySiblings.size} 条：")
            e.storySiblings.forEach { s ->
                extra.append("\n· ").append(s.summary.take(40))
            }
        }
        if (extra.isEmpty()) {
            b.tvDetailExtra.visibility = View.GONE
        } else {
            b.tvDetailExtra.visibility = View.VISIBLE
            b.tvDetailExtra.text = extra.toString()
        }

        val notes = ArrayList<String>()
        when {
            e.isPending -> notes.add("这条是电脑刚整理出来的，还没确认。看着对就点「对，就是这样」；哪里不对点「改一下」。")
            e.isArchived -> notes.add("这条已作废，不进回忆录素材，以后可以点「恢复这条」找回。")
            e.status == "conflict" -> notes.add("这条和别处记录有冲突，请核对下面内容。")
        }
        if (fromCache) notes.add("（这是手机上存的内容，联网后会自动更新）")
        if (notes.isEmpty()) {
            b.tvDetailNote.visibility = View.GONE
        } else {
            b.tvDetailNote.visibility = View.VISIBLE
            b.tvDetailNote.text = notes.joinToString("\n")
        }
    }

    /**
     * 标题取第一小句。
     * 🔴 2026-11-28：原来直接 take(24)，把「…被魔术摊吸引，执」这种半个词截在标题上，很难看。
     * 现在优先在标点处断，断不了才按字数截并补省略号。
     */
    internal fun shortTitle(e: MemoirEvent): String {
        val s = e.summary.ifBlank { e.content }.trim()
        if (s.isBlank()) return "这件事"
        val cut = s.indexOfFirst { it == '，' || it == '。' || it == '；' || it == '、' || it == '！' || it == '？' }
        val head = if (cut in 1..18) s.substring(0, cut) else s.take(18)
        return if (head.length < s.length) "$head…" else head
    }

    private fun clampHeight(sv: ScrollView, ctx: Context) {
        sv.post {
            val maxH = (ctx.resources.displayMetrics.heightPixels * 0.55f).toInt()
            if (sv.height > maxH) {
                sv.layoutParams = sv.layoutParams.also { it.height = maxH }
            }
        }
    }

    /** 供别的页面复用的小工具：一行「时间 · 阶段」 */
    fun timeLine(e: MemoirEvent): String {
        val t = e.timeDisplay.ifBlank { e.timeLabel }
        val c = e.chapter
        return listOf(t, c).filter { it.isNotBlank() }.joinToString(" · ")
    }
}
