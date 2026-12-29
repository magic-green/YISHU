package com.yishu.memoir.record

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Path
import android.util.AttributeSet
import android.view.View
import kotlin.math.abs

/**
 * 示波器型实时波形（暖铜金配色）。
 *
 * 为什么老人特别需要：没有波形时，按了「开始录音」屏幕上只有一个静止的圈，
 * 老人分不清「正在听」还是「坏了/没声音」，会因为紧张而说不出话，
 * 或录完发现是空的。滚动波形 + 说话/静音提示让「麦在采音」一眼可见。
 *
 * 数据由 WavRecorder 的 onWaveform 回调在录音线程推入 push()；
 * 绘制由 RecordFragment 以约 30fps 调 invalidate() 驱动（不在录音线程碰 UI）。
 */
class WaveformView @JvmOverloads constructor(
    context: Context, attrs: AttributeSet? = null, defStyle: Int = 0
) : View(context, attrs, defStyle) {

    companion object {
        const val WINDOW_SECONDS = 8f
        const val NUM_COLS = 360
        private const val SAMPLE_RATE = 16_000
    }

    private val peaks = FloatArray(NUM_COLS)   // 每列峰值（绝对值 0..1）
    private val sign = FloatArray(NUM_COLS)    // 每列主导符号 +1 / -1
    private var writePos = 0
    private var samplesInCol = 0
    private val samplesPerCol = (SAMPLE_RATE * WINDOW_SECONDS / NUM_COLS).toInt().coerceAtLeast(1)

    private val paintLine = Paint().apply {
        style = Paint.Style.STROKE
        strokeWidth = 2.4f
        isAntiAlias = true
        color = 0xFFD8A46A.toInt()   // 暖铜金主线
    }
    private val paintGlow = Paint().apply {
        style = Paint.Style.STROKE
        strokeWidth = 8f
        isAntiAlias = true
        color = 0x55D8A46A.toInt()   // 同色辉光
    }
    private val paintCenter = Paint().apply {
        style = Paint.Style.STROKE
        strokeWidth = 1f
        color = 0x3393A2B8.toInt()   // 中线（次文字色半透明）
    }

    /** 推入一段原始 16bit PCM 采样（录音线程调用，只动数组不碰 UI） */
    fun push(samples: ShortArray, count: Int) {
        for (i in 0 until count) {
            val v = samples[i] / 32768f
            val a = abs(v)
            if (a > peaks[writePos]) {
                peaks[writePos] = a
                sign[writePos] = if (v < 0) -1f else 1f
            }
            samplesInCol++
            if (samplesInCol >= samplesPerCol) {
                samplesInCol = 0
                writePos = (writePos + 1) % NUM_COLS
                peaks[writePos] = 0f
                sign[writePos] = 0f
            }
        }
    }

    fun clear() {
        peaks.fill(0f); sign.fill(0f); writePos = 0; samplesInCol = 0
        postInvalidate()
    }

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        val mid = h / 2f
        canvas.drawLine(0f, mid, w, mid, paintCenter)

        val stepX = w / (NUM_COLS - 1)
        val path = Path()
        for (c in 0 until NUM_COLS) {
            // writePos 是最新列，+1 指向最旧列 → 波形从右向左滚动
            val idx = (writePos + 1 + c) % NUM_COLS
            val x = c * stepX
            val amp = peaks[idx] * (h / 2 * 0.92f)
            val y = mid - sign[idx] * amp
            if (c == 0) path.moveTo(x, y) else path.lineTo(x, y)
        }
        canvas.drawPath(path, paintGlow)
        canvas.drawPath(path, paintLine)
    }
}
