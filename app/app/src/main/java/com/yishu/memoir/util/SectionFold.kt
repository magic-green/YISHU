package com.yishu.memoir.util

import android.content.Context
import android.widget.TextView

/**
 * 列表分组的「折叠收纳」开关（2026-11-27 用户要求：记录页每组默认显示 3 行，其余展开看）。
 *
 * 状态写 SharedPreferences，反复装 APP 不会重置；按钮文案一次说清「现在显示几条、一共几条」，
 * 不让老人猜「下面还有没有」。
 */
class SectionFold(
    context: Context,
    private val key: String,
    private val button: TextView,
    private val onToggle: () -> Unit,
    private val limitCollapsed: Int = 3,
) {
    private val prefs = context.getSharedPreferences("memoir_folds", Context.MODE_PRIVATE)
    var expanded: Boolean = prefs.getBoolean(key, false)
        private set

    /** 折叠时显示几条：读设置页里的全局值（0=全部），默认 3 */
    private fun collapsedLimit(context: Context): Int =
        context.getSharedPreferences("memoir_page_settings", Context.MODE_PRIVATE)
            .getInt("fold_limit", if (limitCollapsed < 0) 0 else limitCollapsed)

    /** 当前这一组最多显示几条 */
    fun <T> take(list: List<T>): List<T> {
        val n = collapsedLimit(contextRef)
        return if (expanded || n <= 0) list else list.take(n)
    }

    private val contextRef: Context = context

    fun refresh(total: Int) {
        val n = collapsedLimit(contextRef)
        button.text = if (expanded || n <= 0) {
            "▴ 收起"
        } else {
            val hidden = total - n
            if (hidden > 0) "▾ 展开全部（还有 $hidden 条）" else "▾ 全部"
        }
        button.contentDescription = if (expanded) "收起这一组" else "展开这一组全部内容"
    }

    init {
        button.setOnClickListener {
            expanded = !expanded
            prefs.edit().putBoolean(key, expanded).apply()
            onToggle()
        }
    }
}
