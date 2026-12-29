package com.yishu.memoir.record

import android.content.Context
import android.media.AudioManager
import android.media.MediaPlayer
import android.media.RingtoneManager
import android.media.ToneGenerator
import android.os.Handler
import android.os.Looper
import android.util.Log

/**
 * 操作音反馈。
 *
 * 为什么要一个全局 silentMode：录音时如果播「上传成功」的提示音，
 * 麦克风会把提示音也录进去，污染这段话。所以录音期间一律静默。
 * （上传队列的通用经验）
 */
object Tone {

    private const val TAG = "Tone"

    /** 录音中 / 转写中置 true，屏蔽所有提示音 */
    @Volatile
    var silentMode: Boolean = false

    /** 上传成功：短促一声，让老人不用看屏幕也知道成了 */
    fun success(ctx: Context) = play(ctx, 0.55f)

    /** 结束录音：比成功音轻一点，提示「已经收着了」 */
    fun stopRecord(ctx: Context) = play(ctx, 0.4f)

    /** 采访引导「滴」一声：提示滴声后开始收音（本地合成，离线也有） */
    fun beep(ctx: Context, durationMs: Int = 220, onDone: (() -> Unit)? = null) {
        Handler(Looper.getMainLooper()).post {
            val tg = try {
                ToneGenerator(AudioManager.STREAM_MUSIC, 90)
            } catch (e: Exception) {
                Log.e(TAG, "提示音初始化失败", e)
                onDone?.invoke()
                return@post
            }
            try {
                tg.startTone(ToneGenerator.TONE_PROP_BEEP, durationMs)
            } catch (_: Exception) {}
            Handler(Looper.getMainLooper()).postDelayed({
                try { tg.release() } catch (_: Exception) {}
                onDone?.invoke()
            }, durationMs.toLong() + 60)
        }
    }

    /**
     * 录音已停止——老人最需要听见的声音（2026-11-25）。
     *
     * 用 ToneGenerator 发两声下行音「叮—咚」，跟系统通知铃声（上传成功）明显不同：
     * 听到这两声就知道「录音停了，说话已经不被记下来了」。
     * 录音期间 silentMode=true 会挡住所有提示音，所以调用方必须先解除静默。
     */
    fun recordStopped(ctx: Context) {
        if (silentMode) return
        val appCtx = ctx.applicationContext
        // ToneGenerator 靠 Looper 发音，从后台线程直接 startTone 会静默失败。
        // 整个播放序列都丢到主线程，调用方是主线程还是后台线程都安全。
        Handler(Looper.getMainLooper()).post {
            if (silentMode) return@post
            val tg = try {
                ToneGenerator(AudioManager.STREAM_ALARM, 90)
            } catch (e: Exception) {
                Log.e(TAG, "提示音初始化失败", e)
                play(appCtx, 0.9f)   // 兜底：退回通知铃声
                return@post
            }
            // 第一声：高音短促「叮」
            try { tg.startTone(ToneGenerator.TONE_PROP_BEEP, 180) } catch (_: Exception) {}
            // 第二声：低一档「咚」，明确「结束了」
            Handler(Looper.getMainLooper()).postDelayed({
                try { tg.startTone(ToneGenerator.TONE_PROP_BEEP2, 320) } catch (_: Exception) {}
                try { tg.release() } catch (_: Exception) {}
            }, 220)
        }
    }

    private fun play(ctx: Context, volume: Float) {
        if (silentMode) return
        try {
            val uri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION) ?: return
            val mp = MediaPlayer.create(ctx.applicationContext, uri) ?: return
            mp.setVolume(volume, volume)
            mp.setOnCompletionListener { it.release() }
            mp.start()
        } catch (e: Exception) {
            Log.e(TAG, "提示音播放失败", e)
        }
    }
}
