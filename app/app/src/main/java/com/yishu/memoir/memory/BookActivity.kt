package com.yishu.memoir.memory

import android.content.Context
import com.yishu.memoir.util.FontScale
import android.content.Intent
import android.os.Bundle
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import com.yishu.memoir.Config
import com.yishu.memoir.R
import com.yishu.memoir.databinding.ActivityBookBinding
import com.yishu.memoir.net.Api
import com.yishu.memoir.net.Coverage
import com.yishu.memoir.util.Feedback
import com.yishu.memoir.util.LocalCache
import kotlinx.coroutines.launch

/**
 * 补录清单（2026-12-15 简化为只读盘点）。
 *
 * 手机上只做两件事：
 *   ① 看「讲了什么 · 还缺什么」——已讲事件 / 没讲完 / 空白年代；
 *   ② 点「刷新盘点」整理；看完缺口点「去补录」回记录页开录。
 * 自传结构编辑、生成成书是低频操作，留在电脑上做。
 */
class BookActivity : AppCompatActivity() {

    override fun attachBaseContext(newBase: Context) {
        super.attachBaseContext(FontScale.wrap(newBase))
    }

    private lateinit var b: ActivityBookBinding
    private val api by lazy { Api(this) }
    private var coverage: Coverage? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        b = ActivityBookBinding.inflate(layoutInflater)
        setContentView(b.root)
        FontScale.relax(b.root)
        supportActionBar?.setDisplayHomeAsUpEnabled(true)
        supportActionBar?.title = "补录清单"

        b.btnRefresh.setOnClickListener { refreshCoverage(active = true) }
        // 盘点看完「没说什么」→ 直接回记录页开录，补上缺的那段
        b.btnGoRecord.setOnClickListener { goRecordAndFinish() }

        // 先把手机上存的那一份盘点摆出来：断网也能查「说过什么、没说过什么」
        api.coverageCached()?.let { c ->
            coverage = c
            renderCoverage(c)
            b.tvCovHeadline.text = c.headline.ifBlank { "还没有可盘点的记录" } +
                getString(R.string.offline_suffix)
        }

        if (!Config.isConfigured(this)) {
            if (coverage == null) {
                b.tvCovHeadline.text = "还没连上服务器，先去设置里填地址和凭证"
                Feedback.toast(this, "还没连上服务器，先去设置里填地址和凭证")
            }
            return
        }
        refreshCoverage(active = false)
    }

    /** 回主界面并落到「记录」页：用户看完缺口就能马上开口补 */
    private fun goRecordAndFinish() {
        val i = Intent(this, com.yishu.memoir.MainActivity::class.java)
            .putExtra(com.yishu.memoir.MainActivity.EXTRA_TAB, "record")
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        startActivity(i)
        finish()
    }

    private fun refreshCoverage(active: Boolean) {
        b.tvCovHeadline.text = if (active) "正在主动整理并盘点…" else "正在盘点…"
        if (active) Feedback.busy(this, "正在整理没处理完的录音，并盘点…")
        lifecycleScope.launch {
            api.coverage(refresh = active)
                .onSuccess { c ->
                    Feedback.close()
                    coverage = c
                    renderCoverage(c)
                    Feedback.done(this@BookActivity, c.headline.ifBlank { "盘好了" })
                }
                .onFailure { e ->
                    Feedback.close()
                    // 手机上有存过的盘点就不算失败：先让人看着，说清楚这是本机那一份
                    val local = coverage ?: api.coverageCached()
                    if (local != null) {
                        coverage = local
                        renderCoverage(local)
                        b.tvCovHeadline.text = local.headline.ifBlank { "还没有可盘点的记录" } +
                            getString(R.string.offline_suffix)
                        Feedback.toast(
                            this@BookActivity,
                            "没连上服务器，先看手机上存的那份（${LocalCache.ago(api.coverageCachedAt())}）",
                        )
                    } else {
                        b.tvCovHeadline.text = "盘点失败：${e.message ?: "未知原因"}"
                        Feedback.fail(this@BookActivity, e)
                    }
                }
        }
    }

    private fun renderCoverage(c: Coverage) {
        b.tvCovHeadline.text = c.headline.ifBlank { "还没有可盘点的记录" }
        val sb = StringBuilder()
        if (c.promiseWords.isNotBlank()) {
            sb.append("【上次您说】\n“${c.promiseWords.take(160)}”\n\n")
        }
        if (c.openThreads.isNotEmpty()) {
            sb.append("【没说完的话】\n")
            c.openThreads.forEach { sb.append("• $it\n") }
            sb.append("\n")
        }
        if (c.spoken.isNotEmpty()) {
            sb.append("【已经讲过（${c.spokenCount} 件）】\n")
            c.spoken.forEach { g ->
                sb.append("▍${g.title}（${g.count} 件）\n")
                g.events.take(20).forEach { e ->
                    val t = e.timeLabel.ifBlank { "" }
                    sb.append("  · ${e.summary.ifBlank { "（未命名）" }}" +
                        if (t.isNotBlank()) " [$t]" else "").append("\n")
                }
                if (g.events.size > 20) sb.append("  …还有 ${g.events.size - 20} 件\n")
            }
            sb.append("\n")
        }
        if (c.unfinished.isNotEmpty()) {
            sb.append("【提到过、还没讲完（${c.unfinishedCount} 件）】\n")
            c.unfinished.take(20).forEach { e ->
                sb.append("  · ${e.summary.ifBlank { "（未命名）" }}\n")
            }
            if (c.unfinished.size > 20) sb.append("  …还有 ${c.unfinished.size - 20} 件\n")
            sb.append("\n")
        }
        if (c.blankYears.isNotEmpty()) {
            sb.append("【还空着的年代——该补录什么】\n")
            c.blankYears.forEach { sb.append("  ○ ${it.hint}\n") }
        }
        if (c.spokenCount == 0 && c.unfinished.isEmpty() && c.blankYears.isEmpty()) {
            sb.append("还没有整理出事件。录一段，再点「刷新盘点」。")
        }
        b.tvCovList.text = sb.toString()
    }

    override fun onDestroy() {
        Feedback.dismiss()
        super.onDestroy()
    }

    override fun onSupportNavigateUp(): Boolean {
        onBackPressed()
        return true
    }
}
