package com.yishu.memoir.util

import android.content.Context
import android.util.Log
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 统一日志落盘（2026-11-20 加）。
 *
 * 背景：用户报「上传没反应」时，APP 一闪退就啥也看不到，只能靠 adb 连电脑抓。
 * 现在每个关键动作（录音/上传请求/响应/失败/页面生命周期）都记一笔到
 * <filesDir>/app.log，滚动保留最近 2000 行，连上电脑 `adb pull` 即可拿全链路。
 *
 * 同时镜像到 logcat（tag=MEMOIR），实时 `adb logcat -s MEMOIR` 也能看。
 */
object AppLog {
    private const val TAG = "MEMOIR"
    private const val LOG_FILE = "app.log"
    private const val MAX_LINES = 2000
    private val ts = SimpleDateFormat("MM-dd HH:mm:ss.SSS", Locale.US)

    @Volatile
    private var dir: File? = null

    fun init(ctx: Context) {
        dir = ctx.filesDir
    }

    private fun logFile(): File? = dir?.let { File(it, LOG_FILE) }

    private fun write(level: String, tag: String, msg: String, throwable: Throwable? = null) {
        val line = "${ts.format(Date())} $level [$tag] $msg"
        when (level) {
            "E" -> if (throwable != null) Log.e(TAG, "$tag: $msg", throwable) else Log.e(TAG, line)
            "W" -> Log.w(TAG, line)
            else -> Log.i(TAG, line)
        }
        try {
            val f = logFile() ?: return
            val sb = StringBuilder(line)
            if (throwable != null) {
                sb.append('\n').append(throwable.stackTraceToString())
            }
            sb.append('\n')
            f.appendText(sb.toString())
            // 超长就裁掉前面一半，避免无限增长
            val lines = f.readLines()
            if (lines.size > MAX_LINES) {
                f.writeText(lines.takeLast(MAX_LINES / 2).joinToString("\n") + "\n")
            }
        } catch (_: Exception) {
            // 日志写入失败绝不能影响主流程
        }
    }

    fun d(tag: String, msg: String) = write("D", tag, msg)
    fun i(tag: String, msg: String) = write("I", tag, msg)
    fun w(tag: String, msg: String) = write("W", tag, msg)
    fun e(tag: String, msg: String, t: Throwable? = null) = write("E", tag, msg, t)

    /** 供崩溃处理器把堆栈也写进同一份日志，便于一次 pull 看全 */
    fun crash(t: Throwable) {
        write("E", "CRASH", "未捕获异常 ${t.javaClass.name}: ${t.message}", t)
    }

    /** 导出日志全文（设置页「导出日志」用，可复制/分享） */
    fun readAll(): String = logFile()?.takeIf { it.exists() }?.readText() ?: "(暂无日志)"
}
