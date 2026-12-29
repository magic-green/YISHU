package com.yishu.memoir.util

import android.content.Context
import android.content.SharedPreferences
import android.widget.Toast
import androidx.appcompat.app.AlertDialog

/**
 * 每页独立设置（2026-11-27 用户要求：记忆/图谱/回忆都有自己的设置面板，右上角常驻齿轮）。
 *
 * 设置全写本机 SharedPreferences「memoir_page_settings」，反复装 APP 不丢；
 * 每一项改完立刻生效（各页面 onResume 会重读），不攒修改队列、不联网。
 */
object PageSettings {
    const val PREFS = "memoir_page_settings"
    const val PAGE_RECORD = "record"
    const val PAGE_GRAPH = "graph"
    const val PAGE_DOCS = "docs"

    fun prefs(c: Context): SharedPreferences =
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun foldLimit(c: Context): Int = prefs(c).getInt("fold_limit", 3)
    fun statRange(c: Context): Int = prefs(c).getInt("stat_range", 7)
    fun graphMinWeight(c: Context): Int = prefs(c).getInt("graph_min_weight", 1)
    fun graphDefaultTab(c: Context): String = prefs(c).getString("graph_tab", "events") ?: "events"
    fun docScope(c: Context): String = prefs(c).getString("doc_scope", "latest") ?: "latest"

    /** 右上角齿轮点开：按当前页显示各自的设置项 */
    fun show(c: Context, page: String, onChanged: (() -> Unit)? = null) {
        val items: List<Pair<String, () -> Unit>> = when (page) {
            PAGE_GRAPH -> listOf(
                "事件列表默认显示" to { choose(c, "图谱默认看哪一类", "graph_tab",
                    listOf("事件" to "events", "人物" to "people")) },
                "关系连线门槛" to { choose(c, "图谱连线门槛", "graph_min_weight",
                    listOf("所有关系" to 1, "只看常在一起（≥2次）" to 2, "强关系（≥3次）" to 3)) },
                "本机数据说明" to { about(c) },
            )
            PAGE_DOCS -> listOf(
                "书稿默认筛选" to { choose(c, "回忆录默认看哪些版本", "doc_scope",
                    listOf("每篇最新版" to "latest", "只看旧版" to "history", "全部版本" to "all")) },
                // 2026-12-02：字体从「宋体/黑体二选一」放开成这台机器真有的几种。
                // 清单由 ReaderFont 探测生成——列出装不了的字体等于骗人。
                "阅读器字体" to {
                    val fonts = ReaderFont.available()
                    choose(c, "正文默认字体", "reader_font",
                        fonts.map { it.label to it.key })
                },
                "阅读器字号" to { choose(c, "正文默认字号", "reader_size",
                    listOf("小" to 17, "中" to 19, "大" to 22, "特大" to 25)) },
                "本机数据说明" to { about(c) },
            )
            else -> listOf(
                "每组默认显示几行" to { choose(c, "记录页每组默认显示", "fold_limit",
                    listOf("3 行" to 3, "5 行" to 5, "10 行" to 10, "全部展开" to 0)) },
                "统计默认范围" to { choose(c, "统计默认看几天", "stat_range",
                    listOf("7 天" to 7, "30 天" to 30)) },
                "本机数据说明" to { about(c) },
            )
        }
        val title = when (page) {
            PAGE_GRAPH -> "记忆 · 图谱设置"
            PAGE_DOCS -> "回忆 · 设置"
            else -> "记录 · 设置"
        }
        AlertDialog.Builder(c)
            .setTitle(title)
            .setItems(items.map { it.first }.toTypedArray()) { _, which ->
                items[which].second()
                onChanged?.invoke()
            }
            .setNegativeButton("关闭", null)
            .show()
    }

    /** 单选设置：值支持 String / Int */
    private fun choose(c: Context, title: String, key: String, options: List<Pair<String, Any>>) {
        val cur = prefs(c).all[key]
        val checked = options.indexOfFirst { (_, v) ->
            (v is Int && cur is Int && v == cur) || (v is String && v == cur)
        }.coerceAtLeast(0)
        AlertDialog.Builder(c)
            .setTitle(title)
            .setSingleChoiceItems(options.map { it.first }.toTypedArray(), checked) { d, which ->
                val v = options[which].second
                prefs(c).edit().apply {
                    if (v is Int) putInt(key, v) else putString(key, v as String)
                }.apply()
                d.dismiss()
                Toast.makeText(c, "已保存", Toast.LENGTH_SHORT).show()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun about(c: Context) {
        AlertDialog.Builder(c)
            .setTitle("关于手机数据")
            .setMessage(
                "缓存、草稿、设置都存在手机里。更新 APP 不会丢；" +
                "只别点「卸载」或「清除数据」，也别在正式版和调试版之间来回装——" +
                "那是两个不同的应用，数据不通用。\n\n" +
                "音频只是上传转写的媒介，按 7 天 / 30 条滚动清理；" +
                "长期留在手机的是文本成品（事件、书稿、图谱、人物）。"
            )
            .setPositiveButton("知道了", null)
            .show()
    }
}
