package com.yishu.memoir.util

import android.content.Context
import java.io.File

/**
 * 手机本地那一份：时间线、人物、图谱、统计都存成 JSON 文件。
 *
 * 为什么要它：以前这些页必须联网才能看，一断网（电梯里、老家没信号、
 * 隧道掉线）就只剩一句「没能连上」。老人会以为记录丢了。
 * 现在每次拉成功就顺手存一份，下次进页面先把这一份亮出来，联网回来再更新。
 *
 * 为什么用文件不用 SQLite：一份时间线 300 条也就一百来 KB，图谱更小，
 * 整份存整份取足够；不用维护 schema，也不会出现「换了版本旧表没迁移」
 * 这类只有开发时才发现的问题。
 *
 * 按 pair_id 分账号存（文件名带后缀），换账号登录不会看到别人的回忆。
 */
object LocalCache {

    private const val DIR = "memoir_offline"

    private fun file(ctx: Context, key: String): File {
        val dir = File(ctx.applicationContext.filesDir, DIR)
        if (!dir.exists()) dir.mkdirs()
        return File(dir, "$key.json")
    }

    fun put(ctx: Context, key: String, body: String) {
        runCatching { file(ctx, key).writeText(body, Charsets.UTF_8) }
    }

    fun get(ctx: Context, key: String): String? {
        val f = file(ctx, key)
        if (!f.exists() || f.length() == 0L) return null
        return runCatching { f.readText(Charsets.UTF_8) }.getOrNull()?.ifBlank { null }
    }

    /** 这一份存下来的时间（毫秒）；没有就是 0 */
    fun stamp(ctx: Context, key: String): Long {
        val f = file(ctx, key)
        return if (f.exists()) f.lastModified() else 0L
    }

    fun drop(ctx: Context, key: String) {
        runCatching { file(ctx, key).delete() }
    }

    /**
     * 人话时间：「刚刚」「12 分钟前」「3 小时前」「昨天」「5 天前」。
     * 老人不看时间戳，只关心「这是老早以前的，还是刚存的」。
     */
    fun ago(ts: Long): String {
        if (ts <= 0L) return "还没有"
        val minutes = (System.currentTimeMillis() - ts) / 60_000L
        return when {
            minutes < 1L -> "刚刚"
            minutes < 60L -> "$minutes 分钟前"
            minutes < 60L * 24 -> "${minutes / 60} 小时前"
            else -> {
                val days = (minutes / (60 * 24)).toInt()
                if (days == 1) "昨天" else "$days 天前"
            }
        }
    }
}
