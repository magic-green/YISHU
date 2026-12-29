package com.yishu.memoir.record

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.sqrt

/**
 * 16kHz / 单声道 / 16bit PCM 录音，边录边写 WAV 文件。
 *
 * 为什么不一次性攒内存：老人可能一口气说半小时，
 * 16kHz*2B = 32KB/s，30 分钟约 57MB，必须流式落盘。
 *
 * 🔴 2026-11-30：**取消 30 分钟上限**。owner 原话：「录音 30 分钟自动停止然后开始上传，
 * 这时候再点录音都没反应……录音30分钟再上传这个逻辑本身就没有必要」。
 * 客户端的活儿只有一件：把他说的原样录下来，什么时候停由他自己决定。
 * 「忘了按停止」这件事交给静音自动收尾（90 秒），不靠硬性截断。
 *
 * WAV 头先写 44 字节占位，停止时回填真实长度（RandomAccessFile seek）。
 */
class WavRecorder {

    companion object {
        const val SAMPLE_RATE = 16_000
        const val CHANNELS = 1
        const val BITS_PER_SAMPLE = 16
        private const val HEADER_SIZE = 44

        // ── VAD 参数（双阈值迟滞，只用于「自动收尾」不做切段）──
        /** 进入说话态的能量阈值（RMS，16bit 满量程 32767） */
        private const val VAD_RMS_ENTER = 500.0
        /** 退出说话态阈值（迟滞，避免字间停顿被判成静音） */
        private const val VAD_RMS_RELEASE = 180.0
        /** 连续 N 次超过进入阈值才算真的开口（滤掉咳嗽、碰麦） */
        private const val SPEECH_STREAK_MIN = 2
        /**
         * 说完后静音多久自动收尾：老人常忘记按「说完了」。
         * 2026-11-25 从 10 秒放宽到 90 秒——老人回忆时停顿十几秒很正常，
         * 10 秒太容易被误判成「说完了」，把一段重要口述硬生生截断。
         */
        const val SILENCE_AUTO_STOP_MS = 90_000L
        /** 静音到这个秒数开始倒数警告，给老人「我还在录，接着说」的机会 */
        const val SILENCE_WARN_SEC = 60L

        /**
         * 停顿多久就把「刚说完的这一段」交出去，边录边传（2026-12-06 owner 定）。
         *
         * 原话：「录音的过程中，中途间隔是很长的，比如说 10 秒或者 8 秒以上，
         *         就可以主动分段上传。当然手机端显示的是每一次录音的总时长，
         *         和分段上传无关。」
         *
         * 为什么 8 秒而不是 3 秒：老人回忆时常停下来想，3~5 秒的停顿是句内停顿，
         * 切了会把一句话腰斩；8 秒以上才是「这一段说完了」。
         * 🔴 切段只影响上传，不影响 UI 计时 —— 页面上显示的仍是整段总时长。
         */
        const val SILENCE_SEGMENT_MS = 8_000L
        /** 一段至少 0.5 秒才值得单独编码上传 */
        private const val SEGMENT_MIN_BYTES = 16_000L
    }

    interface Listener {
        /** 振幅 0..1，用于按钮脉冲；约每 100ms 一次 */
        fun onAmplitude(level: Float)
        /** 说完后长时间静音自动收尾（已经开口过才会触发） */
        fun onSilenceStop()
        /** 原始 PCM 采样，喂示波器波形；每批约 0.5s。默认空实现，兼容旧调用方 */
        fun onWaveform(samples: ShortArray, count: Int) {}
        /** VAD 说话状态：是否检测到说话、能量、静音时长（ms）。默认空实现 */
        fun onVadState(speaking: Boolean, rms: Int, silenceMs: Long) {}

        /**
         * 一段说完了（停顿 ≥8 秒，或录音结束）。
         *
         * 参数是 PCM 在 WAV 文件里的**字节区间**（含 44 字节头偏移），
         * 不是采样数组 —— 录音线程只管往文件里写，编码方自己回读，
         * 谁也不阻塞谁。isLast=true 表示这是整段录音的最后一段。
         */
        fun onSpeechSegment(startByte: Long, endByte: Long, isLast: Boolean) {}
    }

    var listener: Listener? = null

    @Volatile private var running = false
    @Volatile private var paused = false
    @Volatile private var pauseStartedAt = 0L
    private var record: AudioRecord? = null
    private var raf: RandomAccessFile? = null
    private var thread: Thread? = null

    @Volatile private var dataBytes = 0L
    private var startAt = 0L

    // VAD 状态
    private var hasSpoken = false
    private var speechStreak = 0
    private var lastSpeechAt = 0L

    // 切段状态：segStart = 本段在 WAV 里的起始数据字节；cutDone = 这次停顿已经切过了
    @Volatile private var segStart = 0L
    @Volatile private var cutDone = false

    val isRecording: Boolean get() = running
    val isPaused: Boolean get() = paused

    /** 录音中暂停/继续：暂停期间仍排空麦克风缓冲但不写入、不计时长/VAD */
    fun setPaused(p: Boolean) {
        if (p == paused) return
        if (p) {
            pauseStartedAt = System.currentTimeMillis()
            paused = true
        } else {
            paused = false
            val delta = System.currentTimeMillis() - pauseStartedAt
            pauseStartedAt = 0L
            // 暂停的时间不算「安静了很久」，否则恢复后会被静音自动收尾立刻打断
            if (lastSpeechAt > 0L && delta > 0L) lastSpeechAt += delta
        }
    }

    /** 当前已写入的 PCM 字节数（实时字幕按区间取新说的那一段） */
    fun currentDataBytes(): Long = dataBytes

    fun elapsedMs(): Long = if (startAt == 0L) 0L else System.currentTimeMillis() - startAt

    /**
     * 真实音频数据时长（按已写入的 PCM 字节算）。
     * 🔴 修 bug：此前用墙钟 elapsedMs 判"太短"，但 AudioRecord 初始化/首帧延迟、
     * 系统调度卡顿都可能让墙钟走了 1 秒却一个采样都没写进来；反之亦然。
     * 用数据时长判定才能真实反映"到底录到了多少声音"。16kHz×16bit×单声道 = 32000 字节/秒。
     */
    fun audioDataMs(): Long = dataBytes / 32L

    /** 本段是否检测到过说话（VAD 双阈值确认），用于区分"纯静音空录"和"说得短" */
    fun hasDetectedSpeech(): Boolean = hasSpoken

    @SuppressLint("MissingPermission")
    fun start(outFile: File): Boolean {
        if (running) return false
        outFile.parentFile?.mkdirs()

        val minBuf = AudioRecord.getMinBufferSize(
            SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
        )
        if (minBuf <= 0) return false
        val bufBytes = max(minBuf * 2, SAMPLE_RATE / 2 * 2)   // 至少 0.5 秒

        val r = try {
            AudioRecord(
                MediaRecorder.AudioSource.MIC,
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                bufBytes
            )
        } catch (e: Exception) {
            return false
        }
        if (r.state != AudioRecord.STATE_INITIALIZED) {
            r.release()
            return false
        }

        val f = try {
            RandomAccessFile(outFile, "rw")
        } catch (e: Exception) {
            r.release()
            return false
        }
        f.setLength(0)
        f.write(header(0))          // 占位头
        dataBytes = 0L

        // 重置 VAD 状态（上一段的 speaking 状态不能带过来）
        hasSpoken = false
        speechStreak = 0
        lastSpeechAt = 0L
        segStart = 0L
        cutDone = false
        paused = false

        record = r
        raf = f
        running = true
        startAt = System.currentTimeMillis()

        try {
            r.startRecording()
        } catch (e: Exception) {
            releaseAll()
            return false
        }

        thread = Thread({
            val shorts = ShortArray(bufBytes / 2)
            val bb = ByteBuffer.allocate(bufBytes).order(ByteOrder.LITTLE_ENDIAN)
            var lastAmpAt = 0L
            try {
                while (running) {
                    val n = r.read(shorts, 0, shorts.size)
                    if (n <= 0) {
                        if (n == AudioRecord.ERROR_INVALID_OPERATION || n == AudioRecord.ERROR_BAD_VALUE) break
                        continue
                    }
                    if (paused) continue   // 暂停：丢弃这段采样，不写盘、不计时
                    bb.clear()
                    var peak = 0
                    var sumSq = 0.0
                    for (i in 0 until n) {
                        val s = shorts[i]
                        bb.putShort(s)
                        val v = s.toInt()
                        sumSq += v.toDouble() * v
                        val a = abs(v)
                        if (a > peak) peak = a
                    }
                    f.write(bb.array(), 0, n * 2)
                    dataBytes += n * 2L

                    val now = System.currentTimeMillis()

                    // ── VAD：迟滞双阈值，只用来判断「有没有开过口 / 说完多久了」──
                    val rms = if (n > 0) sqrt(sumSq / n) else 0.0
                    val threshold = if (hasSpoken) VAD_RMS_RELEASE else VAD_RMS_ENTER
                    if (rms >= threshold) {
                        if (rms >= VAD_RMS_ENTER) {
                            speechStreak++
                            if (speechStreak >= SPEECH_STREAK_MIN) {
                                hasSpoken = true
                                cutDone = false     // 又开口了，下一次长停顿才能再切
                            }
                        }
                        if (hasSpoken) lastSpeechAt = now
                    } else {
                        speechStreak = 0
                    }

                    // 波形：把原始采样推给示波器（约每批 0.5s 一次，30fps 由 UI 侧 invalidate 驱动）
                    listener?.onWaveform(shorts, n)

                    if (now - lastAmpAt >= 100) {
                        lastAmpAt = now
                        listener?.onAmplitude((peak / 32767f).coerceIn(0f, 1f))
                        // VAD 状态：让 UI 显示「正在听 / 静音 N 秒」，解决"看不出有没有在采音"
                        listener?.onVadState(
                            hasSpoken && now - lastSpeechAt < 600L,
                            rms.toInt(),
                            if (hasSpoken && lastSpeechAt > 0L) now - lastSpeechAt else 0L
                        )
                        // 🔴 2026-12-06：停顿 ≥8 秒就把刚说完这一段交出去（边录边传）。
                        //    只影响上传，不影响页面上的总时长 —— 计时仍按整段走。
                        val silenceMs = if (hasSpoken && lastSpeechAt > 0L) now - lastSpeechAt else 0L
                        if (hasSpoken && !cutDone &&
                            silenceMs >= SILENCE_SEGMENT_MS &&
                            dataBytes - segStart >= SEGMENT_MIN_BYTES
                        ) {
                            val from = segStart
                            val to = dataBytes
                            segStart = to
                            cutDone = true
                            listener?.onSpeechSegment(from, to, false)
                        }
                        // 🔴 2026-11-30：这里原来有个「录满 30 分钟就自动停」的分支，已删除。
                        // 录音什么时候结束由用户决定；静音 90 秒才是「他忘了按停止」的兜底。
                        if (hasSpoken && now - lastSpeechAt >= SILENCE_AUTO_STOP_MS) {
                            listener?.onSilenceStop()
                            break
                        }
                    }
                }
            } catch (_: Exception) {
                // 写盘失败/录音被打断：保持已写内容，stop() 里仍会回填头
            }
        }, "wav-recorder").apply { isDaemon = true; start() }

        return true
    }

    /** 停止并回填 WAV 头，返回录音毫秒数 */
    fun stop(): Long {
        if (!running && raf == null) return 0L
        val ms = elapsedMs()
        running = false
        try { record?.stop() } catch (_: Exception) {}
        try { thread?.join(1500) } catch (_: Exception) {}
        try {
            raf?.let { f ->
                f.seek(0)
                f.write(header(dataBytes))
            }
        } catch (_: Exception) {}
        // 收尾：把最后没切完的那一段也交出去（isLast=true → 服务端收到就拼段入库）
        val tail = dataBytes
        val from = segStart
        segStart = tail
        releaseAll()
        startAt = 0L
        if (tail - from >= 8_000) {
            runCatching { listener?.onSpeechSegment(from, tail, true) }
        }
        return ms
    }

    /** 录音中被打断（如来电）也要能收尾 */
    fun cancel() {
        running = false
        try { record?.stop() } catch (_: Exception) {}
        try { thread?.join(800) } catch (_: Exception) {}
        releaseAll()
        startAt = 0L
        dataBytes = 0L
    }

    private fun releaseAll() {
        try { record?.release() } catch (_: Exception) {}
        try { raf?.close() } catch (_: Exception) {}
        record = null
        raf = null
        thread = null
    }

    /** 标准 44 字节 PCM WAV 头 */
    private fun header(dataLen: Long): ByteArray {
        val byteRate = SAMPLE_RATE * CHANNELS * BITS_PER_SAMPLE / 8
        val blockAlign = CHANNELS * BITS_PER_SAMPLE / 8
        val total = dataLen + HEADER_SIZE - 8
        val b = ByteBuffer.allocate(HEADER_SIZE).order(ByteOrder.LITTLE_ENDIAN)
        b.put("RIFF".toByteArray(Charsets.US_ASCII))
        b.putInt(total.toInt())
        b.put("WAVE".toByteArray(Charsets.US_ASCII))
        b.put("fmt ".toByteArray(Charsets.US_ASCII))
        b.putInt(16)                       // fmt chunk size
        b.putShort(1)                      // PCM
        b.putShort(CHANNELS.toShort())
        b.putInt(SAMPLE_RATE)
        b.putInt(byteRate)
        b.putShort(blockAlign.toShort())
        b.putShort(BITS_PER_SAMPLE.toShort())
        b.put("data".toByteArray(Charsets.US_ASCII))
        b.putInt(dataLen.toInt())
        return b.array()
    }
}
