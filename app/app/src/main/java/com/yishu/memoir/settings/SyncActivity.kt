package com.yishu.memoir.settings

import android.content.Context
import com.yishu.memoir.util.FontScale
import android.content.Intent
import android.os.Bundle
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import com.yishu.memoir.Config
import com.yishu.memoir.R
import com.yishu.memoir.databinding.ActivitySyncBinding
import com.yishu.memoir.memory.BookActivity
import com.yishu.memoir.memory.MemoryActivity
import com.yishu.memoir.net.Api
import com.yishu.memoir.net.OpQueue
import com.yishu.memoir.record.RecordFragment
import com.yishu.memoir.util.Feedback
import com.yishu.memoir.util.LocalCache
import kotlinx.coroutines.launch

/**
 * 数据同步中心（2026-11-27 用户要求）。
 *
 * 🔴 两个方向分清楚（这是这一页的全部目的）：
 *   ① 电脑 → 手机：只读成品（事件/书稿/图谱/人物/录音/统计）。默认显示手机端缓存，
 *      拉一次电脑摘要对比；不一样时点「一键同步」才把电脑的拿下来。绝不写后端。
 *   ② 手机 → 电脑：写操作（事件确认/作废、纠错、回忆录结构设计、录音上传/更新记忆）。
 *      这些各自有入口，本页只做导航，不在这里改数据。
 */
class SyncActivity : AppCompatActivity() {

    override fun attachBaseContext(newBase: Context) {
        super.attachBaseContext(FontScale.wrap(newBase))
    }

    private lateinit var b: ActivitySyncBinding
    private var summaryServer: com.yishu.memoir.net.SyncSummary? = null
    private var syncing = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        supportActionBar?.setDisplayHomeAsUpEnabled(true)
        b = ActivitySyncBinding.inflate(layoutInflater)
        setContentView(b.root)
        FontScale.relax(b.root)
        title = "数据同步"

        b.btnSyncNow.setOnClickListener { doSyncNow() }
        b.btnQueueFlush.setOnClickListener { flushQueue() }
        b.btnGoConfirm.setOnClickListener {
            startActivity(Intent(this, MemoryActivity::class.java))
        }
        b.btnGoEdit.setOnClickListener {
            // 纠错在「最近讲过的事」卡片点开后 —— 直接回记录页去看
            finish()
            Toast.makeText(this, "在「记录」页点一件事，就能纠错", Toast.LENGTH_LONG).show()
        }
        b.btnGoOutline.setOnClickListener {
            startActivity(Intent(this, BookActivity::class.java))
        }
        b.btnGoRecord.setOnClickListener {
            finish()
            Toast.makeText(this, "在「记录」页录音、上传、更新记忆", Toast.LENGTH_LONG).show()
        }

        renderLocal()   // 先画手机那份（默认视图）
        loadServerSummary()
        renderQueue()
    }

    /** 手机端本地缓存的条数 + 存下来的时间 */
    // ── 操作缓冲区（2026-12-02）────────────────────────────────
    /**
     * 手机上的写操作现在先进队列再送，这里把队列的现状说清楚。
     * 「待提交 N」不是出错，是还没送到——网络恢复会自己走。
     */
    private fun renderQueue() {
        lifecycleScope.launch {
            val all = OpQueue.pending(this@SyncActivity)
            val dead = all.filter { it.dead }
            val alive = all.size - dead.size
            when {
                all.isEmpty() -> {
                    b.tvQueueCount.text = "待提交的改动：没有，都和电脑对上了"
                    b.tvQueueHint.text = ""
                    b.btnQueueFlush.isEnabled = false
                }
                alive > 0 && dead.isEmpty() -> {
                    b.tvQueueCount.text = "待提交的改动：$alive 条，等网络通了自动送"
                    b.tvQueueHint.text = all.takeLast(3).joinToString("；") { it.label }
                        .let { "最近：$it" }
                    b.btnQueueFlush.isEnabled = true
                }
                else -> {
                    b.tvQueueCount.text = "待提交的改动：$alive 条在路上，${dead.size} 条送不上去"
                    b.tvQueueHint.text = dead.take(2)
                        .joinToString("；") { "${it.label}（${it.lastError.ifBlank { "没说明原因" }}）" }
                    b.btnQueueFlush.isEnabled = alive > 0
                }
            }
        }
    }

    private fun flushQueue() {
        if (syncing) return
        b.btnQueueFlush.isEnabled = false
        b.tvQueueHint.text = "正在送…"
        lifecycleScope.launch {
            val (ok, left) = OpQueue.flush(this@SyncActivity)
            renderQueue()
            Toast.makeText(
                this@SyncActivity,
                when {
                    ok == 0 && left == 0 -> "没有要送的"
                    ok == 0 -> "这次没送出去（还欠 $left 条），网络好点再试"
                    left == 0 -> "都送到了（$ok 条）"
                    else -> "送出去 $ok 条，还欠 $left 条"
                },
                Toast.LENGTH_LONG,
            ).show()
        }
    }

    override fun onResume() {
        super.onResume()
        if (::b.isInitialized) renderQueue()
    }

    private fun renderLocal() {
        val api = Api(this)
        val events = api.timelineCached()?.size ?: api.timelineRecentCached()?.size ?: 0
        val eventAt = api.timelineCachedAt().takeIf { it > 0 }
        val docs = api.docsCached("all")?.size ?: 0
        val docsAt = api.docsCachedAt("all").takeIf { it > 0 }
        val graph = api.graphCached()
        val gNodes = graph?.nodes?.size ?: 0
        val gEdges = graph?.edges?.size ?: 0
        val graphAt = api.graphCachedAt().takeIf { it > 0 }
        val people = api.peopleCached()?.size ?: 0
        val recs = api.recordingsCached()?.size ?: 0
        val recAt = api.recordingsCachedAt().takeIf { it > 0 }

        b.tvEvents.text = "最近讲过的事：手机存了 $events 条"
        b.tvEventsDetail.text = "手机这份存于 ${LocalCache.ago(eventAt ?: 0L)}"
        b.tvDocs.text = "文学回忆录：手机存了 $docs 篇"
        b.tvDocsDetail.text = "手机这份存于 ${LocalCache.ago(docsAt ?: 0L)}"
        b.tvGraph.text = "记忆图谱：手机 $gNodes 个点 / $gEdges 条线" +
            if (graphAt != null) "（${LocalCache.ago(graphAt)}）" else ""
        b.tvPeople.text = "人物 $people 人 · 录音记录 $recs 段" +
            if (recAt != null) "（${LocalCache.ago(recAt)}）" else ""
    }

    /** 拉电脑摘要，和手机对比；只是读，不改任何数据 */
    private fun loadServerSummary() {
        if (!Config.isConfigured(this)) {
            b.tvSyncHint.text = "还没设置上传凭证，去设置里填一下才能和电脑对"
            return
        }
        b.tvSyncHint.text = "正在读电脑那边的清单…"
        lifecycleScope.launch {
            val api = Api(this@SyncActivity)
            api.syncSummary().onSuccess { s ->
                summaryServer = s
                renderCompare(s)
            }.onFailure {
                val cached = api.syncSummaryCached()
                if (cached != null) {
                    b.tvSyncHint.text = "这次没连上电脑，下面显示上次看到的电脑清单（${LocalCache.ago(api.syncSummaryCachedAt())}）"
                    renderCompare(cached)
                } else {
                    b.tvSyncHint.text = "暂时读不到电脑那边的清单，联网后再来看看"
                }
            }
        }
    }

    private fun renderCompare(s: com.yishu.memoir.net.SyncSummary) {
        val api = Api(this)
        val localEvents = api.timelineCached()?.size ?: api.timelineRecentCached()?.size ?: 0
        val localDocs = api.docsCached("all")?.size ?: 0
        b.tvEvents.text = "最近讲过的事：手机 $localEvents 条 · 电脑 ${s.eventsTotal} 条" +
            diffMark(localEvents, s.eventsTotal)
        b.tvEventsDetail.text = "电脑最新录入 ${fmtTime(s.latestRecordedAt)}；" +
            "其中已确认 ${s.eventsConfirmed} 条、待确认 ${s.eventsPending} 条"
        b.tvDocs.text = "文学回忆录：手机 $localDocs 篇 · 电脑 ${s.docsTotal} 篇" +
            diffMark(localDocs, s.docsTotal)
        b.tvDocsDetail.text = if (s.docs.isEmpty()) "电脑上还没有成文，去「回忆」页写一章"
        else s.docs.take(3).joinToString("；") { it.title + "（第${it.version}版）" }

        b.tvGraph.text = "记忆图谱：电脑 ${s.graphPeople} 个点 / ${s.graphEdges} 条线"
        b.tvPeople.text = "人物 ${s.people} 人 · 录音 ${s.recordings} 段（电脑）"
        b.tvSyncHint.text = if (localEvents != s.eventsTotal || localDocs != s.docsTotal) {
            "⚠ 电脑上有新东西，点下面按钮拿到手机"
        } else {
            "两边一样，是最新的。"
        }
    }

    private fun diffMark(local: Int, server: Int): String = when {
        server > local -> "  ← 电脑更新"
        local > server -> "  （手机这份更新）"
        else -> "  ✓"
    }

    private fun fmtTime(iso: String?): String =
        if (iso.isNullOrBlank()) "未标" else iso.replace("T", " ").take(16)

    /** 一键同步：只拉只读产物，7 项逐个试，结果说清楚（不假装成功） */
    private fun doSyncNow() {
        if (syncing) {
            Toast.makeText(this, "正在同步，稍等一下", Toast.LENGTH_SHORT).show()
            return
        }
        if (!Config.isConfigured(this)) {
            Toast.makeText(this, "去设置里填好凭证再同步", Toast.LENGTH_SHORT).show()
            return
        }
        syncing = true
        b.btnSyncNow.isEnabled = false
        b.btnSyncNow.text = "正在同步…"
        Feedback.busy(this, "正在把电脑的结果拿到手机…")
        lifecycleScope.launch {
            val (ok, failed) = Api(this@SyncActivity).syncAllFromServer()
            Feedback.close()
            syncing = false
            b.btnSyncNow.isEnabled = true
            b.btnSyncNow.text = "一键同步：把电脑的结果拿到手机"
            renderLocal()
            loadServerSummary()
            if (failed.isEmpty()) {
                Feedback.done(this@SyncActivity, "对好了，$ok 项都拿到手机了")
            } else {
                Toast.makeText(
                    this@SyncActivity,
                    "$ok 项拿到了，${failed.joinToString("、")}这次没连上，稍后再点一次",
                    Toast.LENGTH_LONG,
                ).show()
            }
        }
    }

    override fun onSupportNavigateUp(): Boolean {
        finish()
        return true
    }
}
