package com.yishu.memoir.util

import android.content.Context
import android.content.res.Configuration
import android.view.View
import android.view.ViewGroup
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.recyclerview.widget.RecyclerView

/**
 * 大字体（老人模式 · 2026-12-20）
 *
 * 设置页开关打开后，Activity attachBaseContext 时把 Configuration.fontScale 设为 2.0，
 * 所有 sp 字号自动变为普通版两倍（单字宽度约 2 倍）。
 *
 * 因为字号翻倍后很多原本写死 48/52/58dp 的行会裁字，内容页也变长：
 *  - relax(root)：把固定高度的文字控件/文字容器改成 wrap_content + minHeight 原高度，
 *    让卡片和按钮随大字自动撑高；ScrollView/RecyclerView 等滚动容器不动。
 *  - 页面本身都是 ScrollView / 可滚动容器，可以整屏上下滑动。
 */
object FontScale {
    const val PREFS = "memoir_page_settings"
    const val KEY_LARGE_FONT = "large_font"
    const val LARGE_SCALE = 2.0f

    fun isLarge(c: Context): Boolean =
        runCatching {
            c.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .getBoolean(KEY_LARGE_FONT, false)
        }.getOrDefault(false)

    fun setLarge(c: Context, large: Boolean) {
        runCatching {
            c.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit().putBoolean(KEY_LARGE_FONT, large).apply()
        }
    }

    fun wrap(base: Context): Context {
        if (!isLarge(base)) return base
        val cfg = Configuration(base.resources.configuration)
        cfg.fontScale = LARGE_SCALE
        return base.createConfigurationContext(cfg)
    }

    fun relax(root: View?) {
        if (root == null) return
        val lp = root.layoutParams
        if (lp != null && lp.height > 0 && shouldRelax(root)) {
            val old = lp.height
            lp.height = ViewGroup.LayoutParams.WRAP_CONTENT
            root.layoutParams = lp
            if (root.minimumHeight < old) root.minimumHeight = old
        }
        if (root is ViewGroup && root !is RecyclerView && root !is ScrollView) {
            for (i in 0 until root.childCount) {
                relax(root.getChildAt(i))
            }
        }
    }

    private fun shouldRelax(v: View): Boolean {
        if (v is TextView) return true          // TextView / Button / MaterialButton / EditText
        if (v is LinearLayout) return containsText(v)
        return false
    }

    private fun containsText(v: ViewGroup): Boolean {
        for (i in 0 until v.childCount) {
            val c = v.getChildAt(i)
            if (c is TextView) return true
            if (c is ViewGroup && c !is RecyclerView && c !is ScrollView && containsText(c)) return true
        }
        return false
    }
}
