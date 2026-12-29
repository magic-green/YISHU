package com.yishu.memoir.util

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.yishu.memoir.MainActivity

/**
 * 系统通知统一入口（2026-12-14 A1/A7/A13）。
 * 三个通道：录音前台服务（静音常驻）、账号失效、整理完成。
 */
object Notify {
    const val CH_RECORD = "memoir_record"
    const val CH_EVENT = "memoir_event"
    const val ID_RECORDING = 1001
    const val ID_AUTH = 1002
    const val ID_DONE = 1003

    fun ensureChannels(c: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = c.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.createNotificationChannel(
            NotificationChannel(CH_RECORD, "录音进行中", NotificationManager.IMPORTANCE_LOW).apply {
                description = "录音时显示的常驻通知"
                setShowBadge(false)
            }
        )
        nm.createNotificationChannel(
            NotificationChannel(CH_EVENT, "转写与账号提醒", NotificationManager.IMPORTANCE_DEFAULT).apply {
                description = "转写完成、登录失效等提醒"
            }
        )
    }

    fun canPost(c: Context): Boolean =
        Build.VERSION.SDK_INT < 33 || ContextCompat.checkSelfPermission(
            c, Manifest.permission.POST_NOTIFICATIONS
        ) == PackageManager.PERMISSION_GRANTED

    fun show(c: Context, id: Int, channel: String, title: String, text: String, tap: Intent? = null) {
        if (!canPost(c)) return
        ensureChannels(c)
        val nm = c.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val b = NotificationCompat.Builder(c, channel)
            .setSmallIcon(com.yishu.memoir.R.drawable.ic_notify_mic)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setAutoCancel(true)
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
        if (tap != null) {
            val pi = PendingIntent.getActivity(
                c, id, tap,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )
            b.setContentIntent(pi)
        }
        runCatching { nm.notify(id, b.build()) }
    }

    fun cancel(c: Context, id: Int) {
        val nm = c.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        runCatching { nm.cancel(id) }
    }

    /** 点通知回到主界面 */
    fun mainIntent(c: Context): Intent =
        Intent(c, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
}
