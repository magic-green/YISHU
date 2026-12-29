package com.yishu.memoir.memory

import android.content.Context
import com.yishu.memoir.util.FontScale
import android.app.AlertDialog
import android.os.Bundle
import android.view.View
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import com.yishu.memoir.databinding.ActivityReviewBinding
import com.yishu.memoir.net.Api
import com.yishu.memoir.net.MemoirEvent
import com.yishu.memoir.net.OpQueue
import com.yishu.memoir.net.kindLabel
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * 逐条确认（2026-12-15 新增）。
 *
 * 老人手机上最常用的纠错动作是「看一眼，对的点一下」。
 * 原来在图谱页是「都确认 ›」一键全认，错一条也一起认了；
 * 现在改成一次只看一件事：全文、原话都摆出来，四个动作——
 * 「✓ 对，就是这样」「✎ 改一下」「先看下一条 ›」「这条不对，作废」。
 * 确认/作废先进 [OpQueue] 再送，点完立刻翻到下一条；改完自动算确认。
 */
class ReviewActivity : AppCompatActivity() {

    override fun attachBaseContext(newBase: Context) {
        super.attachBaseContext(FontScale.wrap(newBase))
    }

    private lateinit var b: ActivityReviewBinding
    private val api by lazy { Api(this) }

    /** 还没核对完的（跳过的排到队尾） */
    private val remaining = mutableListOf<MemoirEvent>()
    private var originalTotal = 0
    private var current: MemoirEvent? = null
    private var timelineFromCache = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        b = ActivityReviewBinding.inflate(layoutInflater)
        setContentView(b.root)
        FontScale.relax(b.root)

        b.btnReviewDoneBack.setOnClickListener { finish() }
        b.btnReviewTermFix.setOnClickListener {
            TermFixDialog.show(this, lifecycleScope) { load() }
        }
        b.btnReviewConfirm.setOnClickListener { confirmCurrent() }
        b.btnReviewSkip.setOnClickListener {
            if (remaining.size > 1) {
                val first = remaining.removeAt(0)
                remaining.add(first)
            }
            showNext()
        }
        b.btnReviewEdit.setOnClickListener {
            val e = current ?: return@setOnClickListener
            EventEditor.show(this, lifecycleScope, e) { saved ->
                remaining.removeAll { it.id == saved.id || it.id == e.id }
                if (remaining.isEmpty()) showDone() else showNext()
            }
        }
        b.btnReviewArchive.setOnClickListener { askArchive() }

        load()
    }

    private fun load() {
        b.tvReviewLoading.text = "正在翻…"
        b.tvReviewLoading.isClickable = false
        b.tvReviewLoading.setOnClickListener(null)
        b.tvReviewLoading.visibility = View.VISIBLE
        b.cardReview.visibility = View.GONE
        b.llReviewDone.visibility = View.GONE
        b.bottomReview.visibility = View.GONE
        b.tvReviewProgress.text = "正在翻待确认的事…"
        b.progressReview.progress = 0

        lifecycleScope.launch {
            api.timeline(includePending = true, limit = 300, sort = "recent")
                .onSuccess { list ->
                    timelineFromCache = false
                    startWith(list.filter { it.isPending })
                }
                .onFailure { err ->
                    val cached = api.timelineRecentCached() ?: api.timelineCached()
                    if (cached != null) {
                        timelineFromCache = true
                        startWith(cached.filter { it.isPending })
                    } else {
                        b.tvReviewLoading.text =
                            "没加载出来：${err.message ?: "网络不通"}\n\n点这里再试一次"
                        b.tvReviewLoading.isClickable = true
                        b.tvReviewLoading.setOnClickListener { load() }
                    }
                }
        }
    }

    private fun startWith(pending: List<MemoirEvent>) {
        remaining.clear()
        remaining.addAll(pending)
        originalTotal = pending.size
        if (remaining.isEmpty()) showDone() else showNext()
    }

    /** 显示队首这一条；正文/原话再从详情接口拉，拉不到就用手机里存的 */
    private fun showNext() {
        if (remaining.isEmpty()) {
            showDone()
            return
        }
        val e = remaining.first()
        current = e
        b.tvReviewLoading.visibility = View.GONE
        b.llReviewDone.visibility = View.GONE
        b.cardReview.visibility = View.VISIBLE
        b.bottomReview.visibility = View.VISIBLE
        b.btnReviewDoneBack.visibility = View.GONE
        b.btnReviewConfirm.visibility = View.VISIBLE
        b.rowReviewSecondary.visibility = View.VISIBLE
        b.btnReviewArchive.visibility = View.VISIBLE
        render(e, fromCache = timelineFromCache, detailPending = true)
        updateProgress()
        fetchDetail(e)
    }

    private fun fetchDetail(e: MemoirEvent) {
        lifecycleScope.launch {
            api.eventDetail(e.id)
                .onSuccess { fresh ->
                    val i = remaining.indexOfFirst { it.id == e.id }
                    if (i >= 0) remaining[i] = fresh
                    if (current?.id == fresh.id) {
                        current = fresh
                        render(fresh, fromCache = false, detailPending = false)
                    }
                }
                .onFailure { err ->
                    if (current?.id != e.id) return@launch
                    val cached = api.eventDetailCached(e.id)
                    if (cached != null) {
                        current = cached
                        render(cached, fromCache = true, detailPending = false)
                    } else {
                        render(
                            e, fromCache = timelineFromCache, detailPending = false,
                            note = "没连上电脑，正文没拉全：${err.message ?: "网络不通"}（点这里重试）",
                            retry = { fetchDetail(e) },
                        )
                    }
                }
        }
    }

    private fun render(
        e: MemoirEvent,
        fromCache: Boolean,
        detailPending: Boolean,
        note: String = "",
        retry: (() -> Unit)? = null,
    ) {
        b.tvReviewCategory.text = "${e.category} · ${kindLabel(e.kind)}"

        val story = e.timeDisplay.ifBlank { e.timeLabel }
            .ifBlank { e.yearStart?.let { "${it}年" }.orEmpty() }
        val timeParts = ArrayList<String>()
        if (story.isNotBlank()) timeParts.add("时间：$story")
        if (e.chapter.isNotBlank()) timeParts.add("人生阶段：${e.chapter}")
        if (e.topic.isNotBlank()) timeParts.add("主题：${e.topic}")
        if (e.emotion.isNotBlank()) timeParts.add("当时心情：${e.emotion}")
        if (timeParts.isEmpty()) {
            b.tvReviewTime.visibility = View.GONE
        } else {
            b.tvReviewTime.visibility = View.VISIBLE
            b.tvReviewTime.text = timeParts.joinToString("  ·  ")
        }

        if (e.people.isEmpty()) {
            b.tvReviewPeople.visibility = View.GONE
        } else {
            b.tvReviewPeople.visibility = View.VISIBLE
            b.tvReviewPeople.text = "人物：${e.people.joinToString("、")}"
        }

        if (e.place.isBlank()) {
            b.tvReviewPlace.visibility = View.GONE
        } else {
            b.tvReviewPlace.visibility = View.VISIBLE
            b.tvReviewPlace.text = "地点：${e.place}"
        }

        b.tvReviewContent.text = e.content.ifBlank { e.summary }.ifBlank { "（这条还没有内容）" }

        if (e.originalQuote.isBlank()) {
            b.tvReviewQuoteLabel.visibility = View.GONE
            b.tvReviewQuote.visibility = View.GONE
        } else {
            b.tvReviewQuoteLabel.visibility = View.VISIBLE
            b.tvReviewQuote.visibility = View.VISIBLE
            b.tvReviewQuote.text = "“${e.originalQuote}”"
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
            b.tvReviewExtra.visibility = View.GONE
        } else {
            b.tvReviewExtra.visibility = View.VISIBLE
            b.tvReviewExtra.text = extra.toString()
        }

        val notes = ArrayList<String>()
        if (note.isNotBlank()) notes.add(note)
        if (detailPending) notes.add("正在把这条的正文取回来…")
        if (fromCache && !detailPending) notes.add("（这是手机上存的内容，联网后会自动更新）")
        if (notes.isEmpty()) {
            b.tvReviewCacheNote.visibility = View.GONE
            b.tvReviewCacheNote.setOnClickListener(null)
            b.tvReviewCacheNote.isClickable = false
        } else {
            b.tvReviewCacheNote.visibility = View.VISIBLE
            b.tvReviewCacheNote.text = notes.joinToString("\n")
            if (retry != null) {
                b.tvReviewCacheNote.isClickable = true
                b.tvReviewCacheNote.setOnClickListener { retry() }
            } else {
                b.tvReviewCacheNote.setOnClickListener(null)
                b.tvReviewCacheNote.isClickable = false
            }
        }
    }

    private fun updateProgress() {
        val left = remaining.size
        val done = (originalTotal - left).coerceAtLeast(0)
        b.tvReviewProgress.text =
            if (originalTotal > 0) "还有 $left 件等您确认（已核对 $done / $originalTotal）"
            else "还有 $left 件等您确认"
        b.progressReview.progress =
            if (originalTotal > 0) done * 100 / originalTotal else 0
    }

    private fun confirmCurrent() {
        val e = current ?: return
        lifecycleScope.launch {
            OpQueue.enqueue(
                this@ReviewActivity, OpQueue.KIND_EVENT_STATUS,
                "确认「${EventDetailDialog.shortTitle(e)}」",
                JSONObject().put("eventId", e.id).put("status", "confirmed"),
            )
            OpQueue.kick(this@ReviewActivity)
        }
        Toast.makeText(this, "已记下，马上提交", Toast.LENGTH_SHORT).show()
        advance(e)
    }

    private fun askArchive() {
        val e = current ?: return
        AlertDialog.Builder(this)
            .setTitle("这条不算数？")
            .setMessage("作废后这条不再进回忆录素材，但不会删掉——以后还能恢复。")
            .setNegativeButton("算了", null)
            .setPositiveButton("作废") { _, _ ->
                lifecycleScope.launch {
                    OpQueue.enqueue(
                        this@ReviewActivity, OpQueue.KIND_EVENT_STATUS,
                        "作废「${EventDetailDialog.shortTitle(e)}」",
                        JSONObject().put("eventId", e.id).put("status", "archived"),
                    )
                    OpQueue.kick(this@ReviewActivity)
                }
                Toast.makeText(this, "已记下作废，马上提交", Toast.LENGTH_SHORT).show()
                advance(e)
            }
            .show()
    }

    private fun advance(e: MemoirEvent) {
        current = null
        remaining.removeAll { it.id == e.id }
        if (remaining.isEmpty()) showDone() else showNext()
    }

    private fun showDone() {
        current = null
        val done = (originalTotal - remaining.size).coerceAtLeast(0)
        b.tvReviewLoading.visibility = View.GONE
        b.cardReview.visibility = View.GONE
        b.llReviewDone.visibility = View.VISIBLE
        b.bottomReview.visibility = View.VISIBLE
        b.btnReviewConfirm.visibility = View.GONE
        b.rowReviewSecondary.visibility = View.GONE
        b.btnReviewArchive.visibility = View.GONE
        b.btnReviewDoneBack.visibility = View.VISIBLE
        b.tvReviewProgress.text = when {
            originalTotal > 0 -> "共 $originalTotal 件，已核对 $done 件"
            else -> "现在没有待确认的事"
        }
        b.progressReview.progress = 100
        if (originalTotal > 0) {
            b.tvReviewDoneTitle.text = "都确认完了"
            b.tvReviewDoneSub.text = "这些事都核对过了，可以回记忆页看看。"
        } else {
            b.tvReviewDoneTitle.text = "现在没有待确认的事"
            b.tvReviewDoneSub.text = "电脑整理出新的事后，会出现在这里等您看一眼。"
        }
    }
}
