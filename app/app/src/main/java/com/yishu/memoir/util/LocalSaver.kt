package com.yishu.memoir.util

import android.content.ContentValues
import android.content.Context
import android.os.Environment
import android.provider.MediaStore
import java.io.IOException

/**
 * 把回忆录正文 / 图谱 JSON 落到手机「下载/回忆录」目录。
 *
 * minSdk 29 走 MediaStore，不需要申请存储权限，
 * 用户用系统文件管理器就能找到、能转发给家里人。
 * 每版都是纯文本，几十 KB，随便存。
 */
object LocalSaver {

    private const val SUB_DIR = "下载/回忆录"

    fun saveText(
        context: Context,
        fileName: String,
        text: String,
        mime: String = "text/plain",
    ): Result<String> = try {
        val values = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, fileName)
            put(MediaStore.Downloads.MIME_TYPE, mime)
            put(MediaStore.Downloads.RELATIVE_PATH, "${Environment.DIRECTORY_DOWNLOADS}/回忆录")
            put(MediaStore.Downloads.IS_PENDING, 1)
        }
        val resolver = context.contentResolver
        val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
            ?: throw IOException("手机没给存储空间")
        try {
            resolver.openOutputStream(uri)?.use { out ->
                out.write(text.toByteArray(Charsets.UTF_8))
            } ?: throw IOException("写不进文件")
            values.clear()
            values.put(MediaStore.Downloads.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
            Result.success("$SUB_DIR/$fileName")
        } catch (e: Exception) {
            resolver.delete(uri, null, null)
            throw e
        }
    } catch (e: Exception) {
        Result.failure(e)
    }

    /** 文件名不能带这些字符；日期里的冒号也要换掉 */
    fun safeName(raw: String): String =
        raw.trim().replace(Regex("""[\\/:*?"<>|\r\n]"""), "_").take(60)

    /**
     * 把一段录音（二进制）存到手机「下载」，和浏览器下载放一起。
     *
     * 为什么要有（2026-12-06）：安卓版跑在卓易通的容器里，USB/ADB 碰不到它的
     * 私有目录；隧道慢的时候一段 22 分钟录音能传一个小时还传不完。
     * 让 App 自己把文件**写到手机公共下载目录**，然后电脑一条 `hdc file recv` 秒取，
     * 这条命永远比等网络靠谱。
     *
     * minSdk 29 走 MediaStore，不需要任何存储权限。
     */
    fun saveFile(
        context: Context,
        src: java.io.File,
        displayName: String,
        mime: String = "audio/wav",
        subDir: String = "录音",
    ): Result<String> = try {
        val values = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, displayName)
            put(MediaStore.Downloads.MIME_TYPE, mime)
            put(
                MediaStore.Downloads.RELATIVE_PATH,
                "${Environment.DIRECTORY_DOWNLOADS}/$subDir"
            )
            put(MediaStore.Downloads.IS_PENDING, 1)
        }
        val resolver = context.contentResolver
        val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
            ?: throw IOException("手机没给存储空间")
        try {
            resolver.openOutputStream(uri)?.use { out ->
                src.inputStream().use { ins -> ins.copyTo(out, 64 * 1024) }
            } ?: throw IOException("写不进文件")
            values.clear()
            values.put(MediaStore.Downloads.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
            Result.success("下载/$subDir/$displayName")
        } catch (e: Exception) {
            resolver.delete(uri, null, null)
            throw e
        }
    } catch (e: Exception) {
        Result.failure(e)
    }
}
