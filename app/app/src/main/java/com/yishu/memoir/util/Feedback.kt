package com.yishu.memoir.util

import android.app.AlertDialog
import android.content.Context
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import com.yishu.memoir.R

/**
 * 全局操作反馈（2026-11-25 用户明确要求：
 *   「任何点击、操作后都要有及时反馈。需要等待就要提示。不能操作了不知道是否生效。」）
 *
 * 两类反馈：
 *   1. 瞬时反馈 toast(msg)    —— 点完立刻说一句（"已保存"/"没连上"）；
 *   2. 等待反馈 busy(msg)     —— 网络/耗时操作期间显示转圈+文案，自动禁止重复点击，
 *      结束 done()/fail() 自动关闭并给结果。老人能看到"正在办"，不会狂点。
 *
 * 用法（在 Activity/Fragment 里）：
 *   Feedback.busy(this, "正在盘点…")
 *   lifecycleScope.launch {
 *       api.xxx().onSuccess { Feedback.done(this@X, "好了") }
 *                .onFailure { Feedback.fail(this@X, it) }
 *   }
 */
object Feedback {

    private var dialog: AlertDialog? = null
    private val main = Handler(Looper.getMainLooper())

    /** 立刻说一句，主线程安全 */
    fun toast(ctx: Context, msg: String) {
        main.post { Toast.makeText(ctx.applicationContext, msg, Toast.LENGTH_SHORT).show() }
    }

    /** 显示等待提示；重复调用只更新文字，不会叠多个框 */
    fun busy(ctx: Context, msg: String = "正在处理，请稍等…") {
        main.post {
            try {
                if (dialog?.isShowing == true) {
                    dialog?.findViewById<TextView>(R.id.tvBusyMsg)?.text = msg
                    return@post
                }
                val ctxSafe = ctx.applicationContext
                val dp = ctxSafe.resources.displayMetrics.density
                val pad = (22 * dp).toInt()
                val bar = ProgressBar(ctxSafe).apply {
                    isIndeterminate = true
                    val lp = LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.WRAP_CONTENT,
                        LinearLayout.LayoutParams.WRAP_CONTENT,
                    )
                    lp.gravity = Gravity.CENTER
                    layoutParams = lp
                }
                val tv = TextView(ctxSafe).apply {
                    id = R.id.tvBusyMsg
                    text = msg
                    textSize = 15f
                    gravity = Gravity.CENTER
                    setTextColor(ctxSafe.resources.getColor(R.color.text_primary))
                    setPadding(0, (14 * dp).toInt(), 0, 0)
                }
                val box = LinearLayout(ctxSafe).apply {
                    orientation = LinearLayout.VERTICAL
                    setPadding(pad, pad, pad, pad)
                    addView(bar)
                    addView(tv)
                }
                dialog = AlertDialog.Builder(ctx)
                    .setView(box)
                    .setCancelable(false)   // 处理中不能点掉，避免"以为取消了其实还在跑"
                    .show()
            } catch (_: Exception) {
                // 展示失败不能影响业务：退回文字提示
                toast(ctx, msg)
            }
        }
    }

    /** 更新等待文案（多步骤操作，如"写到第 3/8 篇"） */
    fun progress(ctx: Context, msg: String) {
        main.post {
            val tv = dialog?.findViewById<TextView>(R.id.tvBusyMsg)
            if (tv != null) tv.text = msg else toast(ctx, msg)
        }
    }

    /** 关闭等待框并报成功 */
    fun done(ctx: Context, msg: String) {
        close()
        toast(ctx, msg)
    }

    /** 关闭等待框并报失败（用友好文案，不给老人看异常类名） */
    fun fail(ctx: Context, e: Throwable? = null, msg: String? = null) {
        close()
        val text = msg?.takeIf { it.isNotBlank() }
            ?: e?.message?.takeIf { it.isNotBlank() }
            ?: "没成功，稍后再试一次"
        toast(ctx, text)
    }

    /** 只关闭等待框，不弹提示（结果已用别处文字展示时用） */
    fun close() {
        main.post {
            try {
                dialog?.dismiss()
            } catch (_: Exception) {
            }
            dialog = null
        }
    }

    /** Activity/Fragment 销毁时兜底关闭，防窗口泄漏 */
    fun dismiss() = close()
}
