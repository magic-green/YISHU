package com.yishu.memoir.record

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import com.yishu.memoir.util.AppLog
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer

/**
 * PCM(16kHz / 单声道 / 16bit) → AAC-LC **ADTS**(.aac) 32kbps。
 *
 * 为什么要转码（2026-12-06 owner 定）：
 *   16kHz/单声道/16bit = 32KB/s，22 分钟 42MB、60 分钟 115MB。
 *   走 Cloudflare 隧道按 256KB 切片要 150~450 片，任何一片长期失败整段就永远传不完
 *   —— 12-04 那段 22 分钟录音就是这么卡在手机里的。
 *   AAC 32kbps 同样内容只要 4KB/s：22 分钟 5.3MB、60 分钟 14.4MB，小 8 倍。
 *
 * 🔴 为什么输出 ADTS 而不是 m4a：
 *   ADTS 是**裸帧流**，按字节顺序首尾相接就是合法音频，服务端拼段只要顺序写文件；
 *   m4a 每段各有自己的 moov，拼起来要重新封装，服务端就不该干这事。
 *   ffmpeg / faster-whisper 都直接吃 .aac，转写链路零改动。
 *
 * PCM 走 WAV 文件、不经过内存：录音线程只管往 WAV 里写，
 * 这里按「已经写完的字节区间」回读、编码，互不打扰，也不用担心录音缓冲被拖累。
 */
object AacEncoder {

    const val BITRATE = 32_000
    /** 32kbps = 4000 字节/秒，用来在客户端估时长 */
    const val BYTES_PER_SEC = 4_000
    private const val TIMEOUT_US = 20_000L
    private const val WAV_HEADER = 44
    private const val FEED_BYTES = 8 * 1024          // 8KB = 4096 采样 = 256ms

    /**
     * 把 [src] 里 [startByte, endByte) 这段 PCM 编成 ADTS AAC 写到 [dst]。
     *
     * @param startByte 相对文件开头的字节偏移；<44 会被抬到 44（跳过 WAV 头）
     * @param endByte   不含；与 start 同为偶数才对齐采样
     * @return 成功且产出非空
     */
    fun encodeRange(src: File, startByte: Long, endByte: Long, dst: File): Boolean {
        var start = maxOf(startByte, WAV_HEADER.toLong())
        var end = endByte
        if (start % 2 != 0L) start += 1              // 16bit 采样必须 2 字节对齐
        if (end % 2 != 0L) end -= 1
        if (end - start < 3200) {                    // 少于 100ms 不值得编
            AppLog.w("AacEncoder", "区间太短，跳过：${end - start} 字节")
            return false
        }

        var codec: MediaCodec? = null
        var raf: RandomAccessFile? = null
        var out: RandomAccessFile? = null
        return try {
            val fmt = MediaFormat.createAudioFormat(
                MediaFormat.MIMETYPE_AUDIO_AAC, WavRecorder.SAMPLE_RATE, WavRecorder.CHANNELS
            ).apply {
                setInteger(MediaFormat.KEY_AAC_PROFILE, MediaCodecInfo.CodecProfileLevel.AACObjectLC)
                setInteger(MediaFormat.KEY_BIT_RATE, BITRATE)
                setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, FEED_BYTES)
            }
            codec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_AAC)
            codec.configure(fmt, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            codec.start()

            raf = RandomAccessFile(src, "r")
            dst.parentFile?.mkdirs()
            out = RandomAccessFile(dst, "rw")
            out.setLength(0)

            val info = MediaCodec.BufferInfo()
            var fed = 0L                    // 已喂进去的字节数（用来算 pts）
            var pos = start
            val buf = ByteArray(FEED_BYTES)
            var inputDone = false
            var outputDone = false

            while (!outputDone) {
                // ── 喂输入 ──────────────────────────────────────────
                if (!inputDone) {
                    val ii = codec.dequeueInputBuffer(TIMEOUT_US)
                    if (ii >= 0) {
                        val ib = codec.getInputBuffer(ii) ?: ByteBuffer.allocate(0)
                        ib.clear()
                        val want = minOf(FEED_BYTES.toLong(), end - pos).toInt()
                        if (want <= 0) {
                            codec.queueInputBuffer(ii, 0, 0, pts(fed), MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                            inputDone = true
                        } else {
                            raf.seek(pos)
                            raf.readFully(buf, 0, want)
                            ib.put(buf, 0, want)
                            codec.queueInputBuffer(ii, 0, want, pts(fed), 0)
                            fed += want
                            pos += want
                        }
                    }
                }
                // ── 收输出 ──────────────────────────────────────────
                val oi = codec.dequeueOutputBuffer(info, TIMEOUT_US)
                if (oi >= 0) {
                    val ob = codec.getOutputBuffer(oi)
                    if (ob != null && info.size > 0 &&
                        (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG) == 0
                    ) {
                        val frame = ByteArray(info.size)
                        ob.position(info.offset)
                        ob.get(frame, 0, info.size)
                        out.write(adtsHeader(frame.size))
                        out.write(frame)
                    }
                    codec.releaseOutputBuffer(oi, false)
                    if ((info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0) outputDone = true
                } else if (oi == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    // AAC 编码器只报一次格式；ADTS 由我们自己拼头，这里不需要 csd
                }
            }
            val size = out.length()
            AppLog.i("AacEncoder", "编码完成 ${(end - start) / 2000}ms PCM → ${size / 1024}KB AAC（${dst.name}）")
            size > 128
        } catch (e: Exception) {
            AppLog.e("AacEncoder", "编码失败 ${e.javaClass.simpleName}: ${e.message}", e)
            runCatching { dst.delete() }
            false
        } finally {
            runCatching { codec?.stop() }
            runCatching { codec?.release() }
            runCatching { raf?.close() }
            runCatching { out?.close() }
        }
    }

    /** 整个 WAV 文件转 AAC（老草稿兜底：录音时没切段的那一段） */
    fun encodeFile(wav: File, dst: File): Boolean =
        encodeRange(wav, WAV_HEADER.toLong(), wav.length(), dst)

    /** 单段上限 3MB：Cloudflare 隧道对 ≥5MB 的 POST 直接 502，留足余量 */
    const val SEG_SPLIT_BYTES = 3 * 1024 * 1024

    /**
     * 把一段 AAC 按 [maxBytes] 切开，写成 `<firstIndex>.aac`、`<firstIndex+1>.aac` …
     *
     * 为什么能随便切：ADTS 是裸帧流，服务端只是按序号顺序把字节写进同一个文件，
     * 切在哪里都不影响拼回来的结果（拼完和原文件逐字节相同）。
     * 为什么必须切：一整段 22 分钟 AAC 是 5.3MB、60 分钟 14.4MB，
     * 一次 POST 过隧道必 502 —— 这正是「传不上去」的老病根，不能在新路上重演。
     *
     * @return 按序号排好的文件列表（source 本身不删，调用方自己处理）
     */
    fun splitAac(source: File, dir: File, firstIndex: Int,
                 maxBytes: Int = SEG_SPLIT_BYTES): List<File> {
        val out = ArrayList<File>()
        if (!source.exists() || source.length() == 0L) return out
        dir.mkdirs()
        source.inputStream().use { ins ->
            var idx = firstIndex
            val buf = ByteArray(64 * 1024)
            var cur: java.io.OutputStream? = null
            var written = 0
            try {
                while (true) {
                    if (cur == null) {
                        val f = File(dir, String.format("%05d.aac", idx++))
                        out.add(f)
                        cur = f.outputStream()
                        written = 0
                    }
                    val room = maxBytes - written
                    val n = ins.read(buf, 0, minOf(room, buf.size))
                    if (n <= 0) break
                    cur.write(buf, 0, n)
                    written += n
                    if (written >= maxBytes) { cur.close(); cur = null }
                }
            } finally {
                runCatching { cur?.close() }
            }
        }
        // 最后一片如果是空的（正好整除）就删掉，别传空段
        out.filter { it.length() == 0L }.forEach { it.delete() }
        return out.filter { it.exists() && it.length() > 0 }
    }


    private fun pts(fedBytes: Long): Long = fedBytes / 2 * 1_000_000L / WavRecorder.SAMPLE_RATE

    /**
     * 7 字节 ADTS 头（MPEG-4 / LC / 16kHz / 单声道 / 无 CRC）。
     * 采样率索引 16kHz = 8，帧长 = 7 + 负载。
     */
    private fun adtsHeader(payload: Int): ByteArray {
        val len = payload + 7
        val freqIdx = 8                  // 16000Hz
        val chanCfg = WavRecorder.CHANNELS
        return byteArrayOf(
            0xFF.toByte(),
            0xF1.toByte(),                                        // MPEG-4 / layer 0 / no CRC
            (((1 shl 6) or (freqIdx shl 2) or (chanCfg shr 2)) and 0xFF).toByte(),  // profile=LC
            ((((chanCfg and 3) shl 6) or ((len shr 11) and 0x03)) and 0xFF).toByte(),
            (((len shr 3) and 0xFF)).toByte(),
            ((((len and 0x07) shl 5) or 0x1F) and 0xFF).toByte(),
            0xFC.toByte(),
        )
    }
}
