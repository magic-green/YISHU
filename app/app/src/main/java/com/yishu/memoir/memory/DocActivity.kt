package com.yishu.memoir.memory

import android.content.Context
import com.yishu.memoir.util.FontScale
import android.annotation.SuppressLint
import android.os.Bundle
import android.view.View
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.yishu.memoir.Config
import com.yishu.memoir.R
import com.yishu.memoir.databinding.ActivityDocBinding
import com.yishu.memoir.net.Api
import kotlinx.coroutines.launch

/**
 * 回忆录阅读窗（2026-12-06 重构）。
 *
 * owner 定调：「回忆录就是一个 HTML 文件，手机 APP 只是给这个文件加一个阅读窗」。
 * 所以这一页不再自己排版 —— 段落、目录、锚点跳转、A± 字号、深色模式全在网页里，
 * 安卓 / 鸿蒙 / 电脑浏览器看到的**是同一份 HTML**。
 *
 * 换掉的原生能力（都是 owner 明确同意的取舍）：
 *   ✗ 字体探测（改成网页 CSS 指定，双端一致，不再出现「这台机器没这个字体」）
 *   ✗ 选段 → 生成长图（owner：「可以不要，只要能自由选择就行」）
 *   ✓ 长按选字 + 复制：WebView 自带系统菜单，保留
 *
 * 离线：服务端渲染好的整页 HTML 存成 files/books/<docId>.html，
 * 进页面先亮本机那份，再后台拉新的一版，拉到就换（隧道慢也不会白屏）。
 */
class DocActivity : AppCompatActivity() {

    override fun attachBaseContext(newBase: Context) {
        super.attachBaseContext(FontScale.wrap(newBase))
    }

    private lateinit var b: ActivityDocBinding
    private var docId: String = ""
    /** 当前显示的是不是本机缓存（决定提示文案，别误导人） */
    private var showingCache = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        b = ActivityDocBinding.inflate(layoutInflater)
        setContentView(b.root)
        FontScale.relax(b.root)
        supportActionBar?.setDisplayHomeAsUpEnabled(true)

        docId = intent.getStringExtra("doc_id").orEmpty()
        val fallbackTitle = intent.getStringExtra("doc_title").orEmpty()
        supportActionBar?.title = fallbackTitle

        setupWebView()

        val api = Api(this)
        // ① 先开本机那份：断网、隧道抽风都不该给人一个空白页
        val cached = if (docId.isBlank()) null else api.docHtmlCached(docId)
        if (cached != null) {
            showingCache = true
            open(cached)
        } else {
            b.tvHint.text = "正在翻开…"
            b.tvHint.visibility = View.VISIBLE
        }

        // ② 再拉最新的一版（后台替换，不打断阅读）
        if (!Config.isConfigured(this) || docId.isBlank()) {
            if (cached == null) {
                b.tvHint.text = "还没连上服务器，先去设置里填地址和凭证"
                b.tvHint.visibility = View.VISIBLE
            }
            return
        }
        lifecycleScope.launch {
            api.docHtml(docId)
                .onSuccess { html ->
                    val file = api.docHtmlFile(docId)
                    // 没变就别重载，否则正读着会被弹回页面顶部
                    val changed = cached == null || cached.length() != html.toByteArray().size.toLong()
                    if (changed) open(file)
                    showingCache = false
                    b.tvHint.visibility = View.GONE
                }
                .onFailure {
                    if (cached == null) {
                        b.tvHint.text = "暂时读不到这一章，联网后再来"
                        b.tvHint.visibility = View.VISIBLE
                    } else {
                        Toast.makeText(
                            this@DocActivity,
                            "没连上服务器，先看手机上存的那份",
                            Toast.LENGTH_SHORT,
                        ).show()
                    }
                }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun setupWebView() {
        b.webBook.setBackgroundColor(ContextCompat.getColor(this, R.color.bg_page))
        b.webBook.settings.apply {
            // 目录抽屉、锚点跳转、A± 字号、滚动高亮都靠页面里的 JS
            javaScriptEnabled = true
            // 字号存在 localStorage，下次打开还是上次调的大小
            domStorageEnabled = true
            // 正文是本机 files 下的一个 html，用 file:// 打开
            allowFileAccess = true
            allowContentAccess = false
            setSupportZoom(false)
            builtInZoomControls = false
            displayZoomControls = false
            useWideViewPort = true
            loadWithOverviewMode = false
            textZoom = 100
        }
        // 长按选字 → 系统自带「复制/全选」，这就是 owner 要的「能自由选择」
        b.webBook.isLongClickable = true
        b.webBook.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, url: String): Boolean =
                url.startsWith("file://")
        }
    }

    private fun open(file: java.io.File) {
        if (!file.exists()) return
        b.webBook.loadUrl("file://" + file.absolutePath)
    }

    override fun onDestroy() {
        // WebView 不销毁会漏内存，页面反复进出会攒一堆
        runCatching {
            b.webBook.stopLoading()
            b.webBook.loadUrl("about:blank")
            b.webBook.destroy()
        }
        super.onDestroy()
    }
}
