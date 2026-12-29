package com.yishu.memoir.record

import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import com.yishu.memoir.R
import com.yishu.memoir.util.AppLog
import com.yishu.memoir.util.Notify

/**
 * 录音前台服务（2026-12-14 A1）。
 * 没有它时，APP 切后台/锁屏一会儿系统就把麦克风掐了，老人讲到一半的回忆会断。
 * 只在麦克风真正开始采音后启动，停止录音时立即停掉；通知常驻不可划掉。
 */
class RecordService : Service() {

    companion object {
        fun start(ctx: Context) {
            val i = Intent(ctx, RecordService::class.java)
            runCatching {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    ContextCompat.startForegroundService(ctx, i)
                } else {
                    ctx.startService(i)
                }
            }.onFailure { AppLog.e("RecordService", "启动失败：${it.message}", it) }
        }

        fun stop(ctx: Context) {
            runCatching { ctx.stopService(Intent(ctx, RecordService::class.java)) }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        Notify.ensureChannels(this)
        val n = NotificationCompat.Builder(this, Notify.CH_RECORD)
            .setSmallIcon(R.drawable.ic_notify_mic)
            .setContentTitle("忆述正在录音")
            .setContentText("锁屏或切到别的应用也会继续录；回忆述点停止结束")
            .setOngoing(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setContentIntent(
                android.app.PendingIntent.getActivity(
                    this, 0, Notify.mainIntent(this),
                    android.app.PendingIntent.FLAG_UPDATE_CURRENT or
                        android.app.PendingIntent.FLAG_IMMUTABLE
                )
            )
            .build()
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q)
            ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else 0
        runCatching {
            ServiceCompat.startForeground(this, Notify.ID_RECORDING, n, type)
        }.onFailure { AppLog.e("RecordService", "startForeground 失败：${it.message}", it) }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        runCatching {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                stopForeground(STOP_FOREGROUND_REMOVE)
            } else {
                @Suppress("DEPRECATION")
                stopForeground(true)
            }
        }
        super.onDestroy()
    }
}

/**
 * 录音时申请音频焦点（2026-12-14 A1）：正在放音乐/视频的应用会让路；
 * 来电等短暂打断时系统会暂停别的音频，本机录音不停止，通话结束后继续采音。
 */
object AudioFocusHelper {
    private var focusReq: AudioFocusRequest? = null
    private val listener = AudioManager.OnAudioFocusChangeListener { f ->
        AppLog.i("AudioFocus", "焦点变化=$f")
    }

    fun request(ctx: Context): Boolean {
        val am = ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager
            ?: return false
        val attrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_MEDIA)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .build()
        val req = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE)
            .setAudioAttributes(attrs)
            .setOnAudioFocusChangeListener(listener)
            .build()
        focusReq = req
        val r = runCatching { am.requestAudioFocus(req) }.getOrDefault(AudioManager.AUDIOFOCUS_REQUEST_FAILED)
        AppLog.i("AudioFocus", "申请焦点 → $r")
        return r == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
    }

    fun abandon(ctx: Context) {
        val req = focusReq ?: return
        focusReq = null
        runCatching {
            val am = ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager
            am.abandonAudioFocusRequest(req)
        }
        AppLog.i("AudioFocus", "释放焦点")
    }
}
