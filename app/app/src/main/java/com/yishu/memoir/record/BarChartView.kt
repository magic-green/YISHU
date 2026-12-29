package com.yishu.memoir.record

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.util.AttributeSet
import android.view.View

/**
 * 「这几天说了多少」的小柱状图（7 天 / 30 天录音统计）。
 *
 * 为什么值得占这块地方：老人记不住自己坚持了多久。一行「这 7 天说了 5 段」
 * 比任何引导文案都管用 —— 它把「我一直在说」变成看得见的东西。
 *
 * 纯 Canvas 绘制，无第三方依赖：
 * - 柱高按当段最大值归一化，最少留 3dp，保证「那天只说了 1 段」也看得见
 * - 最后一根（今天）用高亮色，其余用主色半透明
 * - 只有柱数 ≤ 10 才画日期标签，30 天模式画出来会糊成一片
 */
class BarChartView @JvmOverloads constructor(
    context: Context, attrs: AttributeSet? = null, defStyle: Int = 0
) : View(context, attrs, defStyle) {

    private var values: IntArray = IntArray(0)
    private var labels: List<String> = emptyList()
    private var hint: String = ""

    private val dp = resources.displayMetrics.density

    private val paintBar = Paint().apply { isAntiAlias = true; color = 0x8CD8A46A.toInt() }
    private val paintToday = Paint().apply { isAntiAlias = true; color = 0xFFF2C88A.toInt() }
    private val paintLabel = Paint().apply {
        isAntiAlias = true
        textSize = 9f * dp
        color = 0xFF71819A.toInt()
        textAlign = Paint.Align.CENTER
    }
    private val paintHint = Paint().apply {
        isAntiAlias = true
        textSize = 12f * dp
        color = 0xFF71819A.toInt()
        textAlign = Paint.Align.CENTER
    }

    private val rect = RectF()

    fun setData(counts: IntArray, dayLabels: List<String> = emptyList(), emptyHint: String = "") {
        values = counts
        labels = if (labelsFit(counts.size)) dayLabels else emptyList()
        hint = emptyHint
        invalidate()
    }

    /** 30 根柱子上再叠日期就是一团糊，超过 10 根就不画标签 */
    private fun labelsFit(n: Int) = n in 1..10

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 0f || h <= 0f) return

        val labelH = if (labels.isNotEmpty()) 14f * dp else 0f
        val barArea = h - labelH

        val total = values.sum()
        if (values.isEmpty() || total == 0) {
            // 空态：画一排最矮的柱子占位，让人一眼看出「这里是个按天排的柱图」；
            // 一句人话由外面的 recStatSummary 说（传进来的 hint 非空时才在这里再加一句）。
            val n = if (values.isEmpty()) 7 else values.size
            val gap = if (n <= 10) 6f * dp else 3f * dp
            val barW = ((w - gap * (n - 1)) / n).coerceAtLeast(2f * dp)
            val minBar = 4f * dp
            val radius = (barW / 2f).coerceAtMost(3f * dp)
            for (i in 0 until n) {
                val left = i * (barW + gap)
                rect.set(left, barArea - minBar, left + barW, barArea)
                canvas.drawRoundRect(rect, radius, radius, if (i == n - 1) paintToday else paintBar)
            }
            if (hint.isNotBlank()) {
                canvas.drawText(hint, w / 2f, h / 2f + 4f * dp, paintHint)
            }
            return
        }

        val n = values.size
        val gap = if (n <= 10) 6f * dp else 3f * dp
        val barW = ((w - gap * (n - 1)) / n).coerceAtLeast(2f)
        val maxV = values.max().coerceAtLeast(1)
        val minBar = 3f * dp
        val radius = (barW / 2f).coerceAtMost(3f * dp)

        for (i in 0 until n) {
            val ratio = values[i].toFloat() / maxV
            val bh = (barArea * ratio).coerceAtLeast(if (values[i] > 0) minBar else 0f)
            if (bh <= 0f) continue
            val left = i * (barW + gap)
            rect.set(left, barArea - bh, left + barW, barArea)
            canvas.drawRoundRect(rect, radius, radius, if (i == n - 1) paintToday else paintBar)
        }

        if (labels.isNotEmpty()) {
            labels.forEachIndexed { i, s ->
                canvas.drawText(s, i * (barW + gap) + barW / 2f, h - 2f * dp, paintLabel)
            }
        }
    }
}
