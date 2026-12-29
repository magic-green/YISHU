package com.yishu.memoir.record

import android.content.Context
import com.yishu.memoir.Config
import com.yishu.memoir.net.Api
import com.yishu.memoir.util.AppLog
import kotlinx.coroutines.runBlocking
import java.io.File
import java.util.concurrent.Executors
import java.util.concurrent.Future
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference

/**
 * 录音过程中的「边录边传」（2026-12-06）。
 *
 * 工作方式：
 *   录音线程写到第 N 个停顿点 → 交出 [start, end) 这段 PCM 字节区间 →
 *   这里在**单线程队列**里做两件事：① 编成 AAC(ADTS) 存到 files/segs/<草稿id>/
 *   ② 立刻 POST 给服务端（final=false）。最后一段 final=true，服务端当场拼段入库。
 *
 * 为什么必须单线程：段是有序的（index 0,1,2…），服务端按 index 顺序拼；
 * 并发编码会让段的先后乱掉。编码本身也很便宜（16kHz 单声道，一秒音频几十毫秒）。
 *
 * 🔴 为什么不在录音线程里直接编：MediaCodec 偶发几十毫秒抖动，
 *    在 AudioRecord 的读循环里卡一下就可能丢采样。录音线程只写 WAV，永远不阻塞。
 *
 * 🔴 段是「附加品」不是「本体」：即使这里全程失败，WAV 还是完整的，
 *    录音结束后 UploadQueue.flush 会用 WAV 兜底重传（整段转 AAC）。
 */
class SegmentSpool(
    private val ctx: Context,
    private val wav: File,
    private val draftId: String,
    private val recordedAt: String,
) {
    private val dir = UploadQueue.segDir(ctx, draftId).apply { mkdirs() }
    private val seq = AtomicInteger(0)
    private val exec = Executors.newSingleThreadExecutor { r ->
        Thread(r, "seg-spool").apply { isDaemon = true }
    }
    private val lastTask = AtomicReference<Future<*>?>(null)
    private val api by lazy { Api(ctx) }

    @Volatile private var ack = 0
    @Volatile private var durMs = 0L
    @Volatile private var stopped = false

    /** 录音线程调：交出一段 PCM（字节区间，含 44 字节 WAV 头偏移） */
    fun submit(start: Long, end: Long, isLast: Boolean) {
        if (stopped) return
        val f = exec.submit { work(start, end, isLast) }
        lastTask.set(f)
    }

    /** 等队列里所有段处理完（最多等 [ms]），然后关线程。上传协程在 flush 前调它。 */
    fun awaitIdle(ms: Long = 20_000) {
        stopped = true
        lastTask.get()?.let { runCatching { it.get(ms, TimeUnit.MILLISECONDS) } }
        runCatching { exec.shutdown() }
        runCatching { exec.awaitTermination(2, TimeUnit.SECONDS) }
    }

    private fun work(start: Long, end: Long, isLast: Boolean) {
        if (end - start < 8_000) return
        durMs = maxOf(durMs, end / 32L)          // 32 字节 = 1ms（16kHz×16bit×单声道）

        // ① 编码到临时文件，成功了才占号 —— 失败不留空洞，服务端按序号拼不会错位
        val tmp = File(dir, "tmp_${System.nanoTime()}.aac")
        if (!AacEncoder.encodeRange(wav, start, end, tmp)) {
            AppLog.w("SegmentSpool", "段编码失败，跳过（flush 会整段兜底）")
            tmp.delete()
            return
        }
        // ② 一次口述可能连说十几分钟不换气 → 编码结果可能 >3MB，按 3MB 切成多段
        //    （5MB 以上的 POST 过隧道必 502，这是老病根，不能在新路上重演）
        val base = seq.get()
        val parts = AacEncoder.splitAac(tmp, dir, base)
        tmp.delete()
        if (parts.isEmpty()) {
            AppLog.w("SegmentSpool", "切段后为空，跳过")
            return
        }
        seq.set(base + parts.size)
        UploadQueue.writeSegState(dir, UploadQueue.SegState(ack, isLast, durMs))
        val bytes = parts.sumOf { it.length() }
        AppLog.i("SegmentSpool", "第 ${base + 1}~${base + parts.size} 段就绪：${bytes / 1024}KB | final=$isLast")

        // ③ 立刻传出去（没配服务器就先留着，flush 之后补）
        if (!Config.isConfigured(ctx)) {
            AppLog.i("SegmentSpool", "还没配置服务器，段先留在手机上")
            return
        }
        for ((n, f) in parts.withIndex()) {
            val idx = base + n
            val last = isLast && n == parts.size - 1
            val r = runBlocking {
                api.uploadAudioSegment(
                    file = f, recordedAt = recordedAt,
                    durationSec = (durMs / 1000).toInt().coerceAtLeast(1),
                    uploadId = draftId, index = idx, final = last,
                )
            }
            r.fold(
                onSuccess = {
                    ack = idx + 1
                    UploadQueue.writeSegState(dir, UploadQueue.SegState(ack, isLast, durMs))
                    AppLog.i("SegmentSpool", "第 ${idx + 1} 段已上传（服务端确认 $ack 段）")
                    if (last && it.done) {
                        // 整段已在服务端拼好入库 → 这段录音不用再进待传队列
                        UploadQueue.markDraftDone(ctx, draftId, it.recordingId)
                        AppLog.i("SegmentSpool", "整段已入库 recording_id=${it.recordingId}")
                    }
                },
                onFailure = {
                    // 这一段没上去，后面的先不传（服务端按序号拼，跳号会缺一段中间的话）
                    AppLog.w("SegmentSpool", "第 ${idx + 1} 段暂未传上：${it.message}（录音结束后自动重试）")
                    return@fold
                },
            )
            if (ack <= idx) break
        }
    }
}
