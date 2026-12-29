package com.yishu.memoir

import android.content.Context
import com.yishu.memoir.util.FontScale
import android.os.Bundle
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.fragment.app.Fragment
import androidx.lifecycle.lifecycleScope
import com.yishu.memoir.databinding.ActivityMainBinding
import com.yishu.memoir.memory.DocFragment
import com.yishu.memoir.memory.GraphFragment
import com.yishu.memoir.net.Api
import com.yishu.memoir.record.RecordFragment
import com.yishu.memoir.util.AppLog
import com.yishu.memoir.util.PageSettings
import kotlinx.coroutines.launch

class MainActivity : AppCompatActivity() {

    override fun attachBaseContext(newBase: Context) {
        super.attachBaseContext(FontScale.wrap(newBase))
    }

    companion object {
        /** 从盘点页「去补录」回来时指定落到哪一屏：record / graph / docs */
        const val EXTRA_TAB = "extra_tab"
    }

    private lateinit var b: ActivityMainBinding

    // 底部三屏严格对应设计稿：记录 / 图谱 / 回忆
    // 原「时间线 / 人物」从记录页“查看全部 ›”进入，不再占底部格子
    private val record by lazy { RecordFragment() }
    private val graph by lazy { GraphFragment() }
    private val docs by lazy { DocFragment() }
    private var current: Fragment? = null
    private var currentTag: String = "record"
    private var lastUpdateCheckAt: Long = 0L
    private var appliedLargeFont: Boolean = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        appliedLargeFont = FontScale.isLarge(this)
        // 录音是纯本地功能，启动直接进主界面，绝不以登录为门禁。
        // 登录只为上传/下载服务：没登录照样录音、草稿留手机，登录后再补传。
        b = ActivityMainBinding.inflate(layoutInflater)
        setContentView(b.root)
        FontScale.relax(b.root)

        b.bottomNav.setOnItemSelectedListener { item ->
            when (item.itemId) {
                R.id.nav_record -> { show(record, "record"); true }
                R.id.nav_memory -> { show(graph, "graph"); true }
                R.id.nav_doc -> { show(docs, "docs"); true }
                else -> false
            }
        }

        if (savedInstanceState == null) {
            b.bottomNav.selectedItemId = navIdFor(intent.getStringExtra(EXTRA_TAB))
        }

        // A15：首次使用先说明录音用途/谁能看/怎么删（《个人信息保护法》敏感信息告知）
        if (!Config.privacyAccepted(this)) showPrivacyNotice()
        // A14：启动时比对后端版本源，有新版本提示一次
        checkUpdate()

        // 右上角常驻齿轮：按当前页弹各自的设置面板，改完让当前页重读设置
        b.btnPageSettings.setOnClickListener {
            PageSettings.show(this, currentTag) {
                when (val f = current) {
                    is RecordFragment -> { f.reloadSettings(); f.reloadRecordings() }
                    is GraphFragment -> f.reload()
                    is DocFragment -> f.reload()
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        // 设置页切换了大字体：回来时重建页面应用新字号
        if (FontScale.isLarge(this) != appliedLargeFont) {
            recreate()
            return
        }
        // 回到前台补查一次版本（10 分钟节流；同一版本只提示一次）
        if (System.currentTimeMillis() - lastUpdateCheckAt > 10 * 60 * 1000L) checkUpdate()
    }

    /** 已经在栈里时再带 extra 进来（盘点页「去补录」），切到目标屏而不是新建实例 */
    override fun onNewIntent(intent: android.content.Intent?) {
        super.onNewIntent(intent)
        intent ?: return
        setIntent(intent)
        b.bottomNav.selectedItemId = navIdFor(intent.getStringExtra(EXTRA_TAB))
    }

    private fun showPrivacyNotice() {
        AlertDialog.Builder(this)
            .setTitle(R.string.privacy_title)
            .setMessage(R.string.privacy_message)
            .setCancelable(false)
            .setPositiveButton(R.string.privacy_ok) { _, _ ->
                Config.setPrivacyAccepted(this)
            }
            .show()
    }

    private fun checkUpdate() {
        if (!Config.isConfigured(this)) return
        lastUpdateCheckAt = System.currentTimeMillis()
        val appCtx = applicationContext
        lifecycleScope.launch {
            Api(appCtx).appVersion().onSuccess { v ->
                val cur = BuildConfig.VERSION_CODE
                if (v.versionCode > cur && v.versionCode > Config.updateSeenCode(appCtx)) {
                    Config.setUpdateSeenCode(appCtx, v.versionCode)
                    if (!isFinishing) AlertDialog.Builder(this@MainActivity)
                        .setTitle("发现新版本 v${v.versionName}")
                        .setMessage(
                            (if (v.notes.isNotBlank()) v.notes + "\n\n" else "") +
                                "当前版本 v${BuildConfig.VERSION_NAME}。请让家人帮您安装新版本。"
                        )
                        .setPositiveButton("知道了", null)
                        .show()
                }
            }.onFailure { AppLog.i("Update", "检查更新失败：${it.message}") }
        }
    }

    /** 让别的页面直接切到某个底部页签（记录页「查看全部」→ 记忆） */
    fun showTab(tab: String) {
        b.bottomNav.selectedItemId = navIdFor(tab)
    }

    private fun navIdFor(tab: String?): Int = when (tab) {
        "graph" -> R.id.nav_memory
        "docs" -> R.id.nav_doc
        else -> R.id.nav_record
    }

    private fun show(f: Fragment, tag: String) {
        val fm = supportFragmentManager
        val tx = fm.beginTransaction()
        val existing = fm.findFragmentByTag(tag) ?: f
        if (!existing.isAdded) tx.add(R.id.fragmentHost, existing, tag)
        current?.let { if (it !== existing && it.isAdded) tx.hide(it) }
        tx.show(existing)
        tx.commitAllowingStateLoss()
        current = existing
        currentTag = tag
    }
}
