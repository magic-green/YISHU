package com.yishu.memoir.record

import android.content.Context
import com.yishu.memoir.Config
import com.yishu.memoir.net.Api
import com.yishu.memoir.net.ApiError
import com.yishu.memoir.util.AppLog
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap

/**
 * 本地草稿队列：录完先落盘，上传成功才删。
 * 断网、切后台、进程被杀都不会丢录音 —— 这是老人最在意的一点。
 *
 * 跨实例共享的上传状态表（4 态）与失败原因：
 * 让列表能实时显示每段"待传/上传中/已传/失败"，而不是只有一个笼统的重试条。
 */
object UploadQueue {

    private const val PREF_MARKS = "memoir_upload_marks"

    const val STATE_PENDING = 0
    const val STATE_UPLOADING = 1
    const val STATE_UPLOADED = 2
    const val STATE_FAILED = 3
    /** 太大了，别走公网：等插 USB 让电脑直接取（2026-11-30） */
    const val STATE_WAIT_PC = 4

    /**
     * 🔴 2026-12-06 取消 40MB 硬阈值。
     *
     * 原做法：超过 40MB 就不自动传、标 STATE_WAIT_PC 等插 USB。
     * 后果（owner 12-04 实际遇到）：22 分钟录音 42MB，按旧规则永远不自动上传，
     * 手机里躺着一段「已经录好、再也不会传」的回忆 —— 这不能接受。
     *
     * 现在：先在手机端转 AAC（32kbps，小 8 倍），再按停顿切段上传，
     * 一段变成几百 KB。阈值不再需要，STATE_WAIT_PC 只保留给「用户自己选择等电脑」。
     */
    @Deprecated("已不再按大小放弃上传；转 AAC + 切段后一段只有几百 KB")
    fun tooBig(d: Draft): Boolean = false

    /** 跨实例共享的上传状态表，列表刷新能实时反映 */
    val stateMap = ConcurrentHashMap<String, Int>()

    /** 每段最近的失败原因（给列表里显示，便于定位"为什么没传上去"） */
    val failReasons = ConcurrentHashMap<String, String>()

    /** 上传开始时刻：用来识别「卡在上传中」的僵尸状态 */
    private val uploadingSince = ConcurrentHashMap<String, Long>()

    /**
     * 同一段录音同时只允许跑一个上传。
     *
     * 为什么必须加（2026-11-26 事故）：进页面 onResume 会自动补传，用户又会点「上传 N 段」，
     * 两条 flush 就同时跑同一段；改版前每段还要把整份 57MB 读进内存，
     * 5 个并发 = 5×57MB → 直接 OutOfMemoryError 闪退，而且谁都传不完。
     */
    private val inflight = java.util.Collections.synchronizedSet(mutableSetOf<String>())

    private fun acquire(id: String): Boolean = inflight.add(id)
    private fun release(id: String) {
        inflight.remove(id)
    }

    /** 超过 10 分钟还显示上传中就自动打回待传（长录音 + 慢网可能确实要几分钟） */
    private const val UPLOAD_STUCK_MS = 10 * 60 * 1000L

    private fun markUploading(id: String) {
        stateMap[id] = STATE_UPLOADING
        uploadingSince[id] = System.currentTimeMillis()
        failReasons.remove(id)
    }

    fun getState(ctx: Context, id: String): Int {
        val s = stateMap[id]
        if (s == STATE_UPLOADING) {
            val since = uploadingSince[id] ?: 0L
            if (System.currentTimeMillis() - since > UPLOAD_STUCK_MS) {
                // 老版本切页面会把协程取消、状态却留在上传中；这里自愈，让它重新可重试
                stateMap[id] = STATE_PENDING
                uploadingSince.remove(id)
                failReasons[id] = "上次上传中断，已重新排队"
                return STATE_PENDING
            }
        }
        return s ?: if (isUploaded(ctx, id)) STATE_UPLOADED else STATE_PENDING
    }

    /**
     * 音频滚动窗：7 天 / 30 条，超出就删。
     *
     * 🔴 口径与电脑端一致（2026-11-26 用户定）：
     *   「音频只在录音上传转写这时作为媒介，之后音频就不需要了，
     *     音频滚动窗（7天30条）外电脑上和手机上都要删除，不用留。」
     * 手机上和电脑上留的都只是**成品**（转写稿 / 事件 / 人物 / 图谱），
     * 音频只保留一个能回听、能确认「我真录进去了」的窗口。
     */
    private const val RETAIN_DAYS = 7L
    private const val RETAIN_MAX_UPLOADED = 30

    data class Draft(
        val id: String,
        val wav: File,
        val meta: File,
        val recordedAt: String,
        val durationMs: Long,
    )

    fun draftsDir(ctx: Context): File =
        File(ctx.filesDir, "drafts").apply { mkdirs() }

    // ── 上传标记：成功不删文件，只打标（可回放、可追查）──
    private fun marks(ctx: Context) =
        ctx.getSharedPreferences(PREF_MARKS, Context.MODE_PRIVATE)

    /**
     * 这一段是否传成功过。
     *
     * 🔴 2026-11-30 加 runCatching：这个键的类型只要不是 boolean，
     *    `getBoolean` 会抛 ClassCastException 把整个记录页崩掉
     *    （当时是电脑端用脚本写标记，写成了 `<string>`，真机上崩了一次）。
     *    标记坏了顶多算"没传过"，不值得让 APP 起不来。
     */
    fun isUploaded(ctx: Context, id: String): Boolean =
        runCatching { marks(ctx).getBoolean("up::$id", false) }.getOrDefault(false)

    private fun markUploaded(ctx: Context, id: String) {
        marks(ctx).edit().putBoolean("up::$id", true).apply()
        stateMap[id] = STATE_UPLOADED
        uploadingSince.remove(id)
        failReasons.remove(id)
    }

    private fun clearMark(ctx: Context, id: String) {
        marks(ctx).edit().remove("up::$id").apply()
        stateMap.remove(id)
        uploadingSince.remove(id)
        failReasons.remove(id)
    }

    /** 列表用：草稿 + 当前状态 + 失败原因 */
    data class DraftView(val draft: Draft, val state: Int, val reason: String)

    private fun nowIso(): String =
        SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).format(Date())

    /** 录音结束后登记一条草稿（wav 已在 drafts 目录里） */
    fun save(wav: File, recordedAt: String, durationMs: Long): Draft {
        val id = wav.nameWithoutExtension
        val meta = File(wav.parentFile, "$id.json")
        val o = JSONObject()
            .put("id", id)
            .put("recorded_at", recordedAt)
            .put("duration_ms", durationMs)
            .put("created_at", nowIso())
        meta.writeText(o.toString(), Charsets.UTF_8)
        return Draft(id, wav, meta, recordedAt, durationMs)
    }

    fun newWavFile(ctx: Context): File {
        val ts = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date())
        val name = "r_${ts}_${UUID.randomUUID().toString().take(6)}.wav"
        return File(draftsDir(ctx), name)
    }

    // ── 边录边传：分段状态（2026-12-06）────────────────────────────
    /** AAC 分段临时目录：files/segs/<草稿id>/00000.aac … + state.json */
    fun segDir(ctx: Context, id: String): File = File(File(ctx.filesDir, "segs"), id)

    /** 分段进度：ack = 服务端已确认收到的段数（从 0 连续）；finalReady = 最后一段是否已就绪 */
    data class SegState(val ack: Int, val finalReady: Boolean, val durMs: Long)

    fun readSegState(dir: File): SegState {
        val f = File(dir, "state.json")
        if (!f.exists()) return SegState(0, false, 0L)
        return runCatching {
            val o = JSONObject(f.readText(Charsets.UTF_8))
            SegState(o.optInt("ack", 0), o.optBoolean("final_ready", false), o.optLong("dur_ms", 0L))
        }.getOrDefault(SegState(0, false, 0L))
    }

    fun writeSegState(dir: File, st: SegState) {
        runCatching {
            dir.mkdirs()
            File(dir, "state.json").writeText(
                JSONObject()
                    .put("ack", st.ack)
                    .put("final_ready", st.finalReady)
                    .put("dur_ms", st.durMs)
                    .toString(),
                Charsets.UTF_8,
            )
        }
    }

    /** 这个草稿已有几段编好的 AAC */
    fun segCount(dir: File): Int =
        dir.listFiles { f -> f.isFile && f.extension == "aac" }?.size ?: 0

    /**
     * 正在录制的草稿不能进上传队列。
     *
     * 为什么：WAV 头还是 44 字节占位、数据边写边变，这时候去编码/上传只会得到半截垃圾，
     * 服务端还会把它当成本段成品入库。录音结束才允许补传。
     */
    private val recordingNow = java.util.Collections.synchronizedSet(mutableSetOf<String>())

    fun markRecordingStart(id: String) { recordingNow.add(id) }
    fun markRecordingEnd(id: String) { recordingNow.remove(id) }
    fun isRecordingNow(id: String): Boolean = recordingNow.contains(id)

    /** 一段音频成功入库：打标 + 清掉 AAC 临时目录（WAV 仍留着给老人回放/7 天窗口清理） */
    fun markDraftDone(ctx: Context, id: String, recordingId: String? = null) {
        markUploaded(ctx, id)
        if (recordingId != null) lastRecordingIds[id] = recordingId
        segDir(ctx, id).deleteRecursively()
    }

    /** 刚传完的 recording_id（页面上想直接跳去看时用） */
    val lastRecordingIds = ConcurrentHashMap<String, String>()

    /** 未上传的草稿，按时间正序（先录的先传） */
    fun pending(ctx: Context): List<Draft> {
        val dir = draftsDir(ctx)
        val wavs = dir.listFiles { f -> f.isFile && f.extension == "wav" } ?: return emptyList()
        return wavs.sortedBy { it.name }.mapNotNull { wav ->
            if (wav.length() <= 44) {           // 只有头没有数据，视为废弃
                wav.delete()
                return@mapNotNull null
            }
            // 已上传的还留着（可回放），不再进待传队列
            if (isUploaded(ctx, wav.nameWithoutExtension)) return@mapNotNull null
            val meta = File(wav.parentFile, "${wav.nameWithoutExtension}.json")
            var recordedAt = nowIso()
            var dur = 0L
            if (meta.exists()) {
                runCatching {
                    val o = JSONObject(meta.readText(Charsets.UTF_8))
                    recordedAt = o.optString("recorded_at", recordedAt)
                    dur = o.optLong("duration_ms", 0L)
                }
            }
            Draft(wav.nameWithoutExtension, wav, meta, recordedAt, dur)
        }
    }

    fun count(ctx: Context): Int = pending(ctx).size

    /**
     * 有多少段在「等电脑来取」。
     *
     * 2026-12-06 起恒为 0：转 AAC + 切段后一段只有几百 KB，不再有「太大传不上去」这回事。
     * 保留函数是为了页面上那几张统计卡不用大改（少一处改动就少一个坑）。
     */
    fun waitPcCount(ctx: Context): Int = 0

    /**
     * 同一时刻只允许跑一轮 flush。
     *
     * 🔴 2026-11-30：上传不再阻塞录音之后，「前一段在传、用户又开始录、录完又触发一轮」
     * 变成常态。两轮 flush 并发读同一份 drafts 目录会互相抢文件、日志也串。
     * 用互斥串行化，并且**待传列表在拿到锁之后才读** —— 后面那一轮自然会把刚录的那段带上。
     */
    private val flushLock = Mutex()

    /**
     * 逐条上传。返回 (成功数, 失败数)。
     * 遇到网络错误立刻停下，别把后面的也耗光 —— 等下次再试。
     */
    suspend fun flush(ctx: Context): Pair<Int, Int> = flushLock.withLock {
        withContext(Dispatchers.IO) {
            val api = Api(ctx)
            var ok = 0
            var fail = 0
            // 🔴 必须在锁内读：锁外读到的可能是上一轮的旧快照，会漏掉刚录进来的那段
            val pendings = pending(ctx)
            AppLog.i("UploadQueue", "flush 开始：待传 ${pendings.size} 段，base=${Config.baseUrl(ctx)}")
            for (d in pendings) {
                // 正在录的那一段：WAV 头还是占位、数据还在长，不能拿去编码/上传
                if (recordingNow.contains(d.id)) {
                    AppLog.i("UploadQueue", "跳过 ${d.id}：这段正在录，录完再传")
                    continue
                }
                if (!acquire(d.id)) {
                    AppLog.i("UploadQueue", "跳过 ${d.id}：这一段已经在传了，不重复开")
                    continue
                }
                try {
                    markUploading(d.id)
                    val t0 = System.currentTimeMillis()
                    AppLog.i("UploadQueue", "→ 请求 ${d.id} | ${d.wav.length()}B | dur=${d.durationMs}ms | recordedAt=${d.recordedAt}")
                    val r = try {
                        uploadDraft(ctx, api, d)
                    } catch (e: CancellationException) {
                        // 协程被取消时不要留个「上传中」的僵尸状态
                        stateMap[d.id] = STATE_PENDING
                        uploadingSince.remove(d.id)
                        AppLog.w("UploadQueue", "← ${d.id} 协程取消，打回待传")
                        throw e
                    } catch (e: Exception) {
                        AppLog.e("UploadQueue", "← ${d.id} 未预期异常 ${e.javaClass.name}: ${e.message}", e)
                        fail++
                        stateMap[d.id] = STATE_FAILED
                        failReasons[d.id] = e.message ?: "上传异常"
                        continue
                    }
                    val cost = System.currentTimeMillis() - t0
                    if (r.isSuccess) {
                        markDraftDone(ctx, d.id)
                        ok++
                        AppLog.i("UploadQueue", "← ${d.id} 成功，耗时 ${cost}ms")
                    } else {
                        fail++
                        val e = r.exceptionOrNull()
                        val reason = e?.message ?: "上传失败"
                        // 401：凭证失效 —— 草稿留待传，不标失败，等重新登录后补传（A7）
                        if ((e as? ApiError)?.code == 401 ||
                            com.yishu.memoir.util.AuthGuard.isExpired(ctx)
                        ) {
                            stateMap[d.id] = STATE_PENDING
                            failReasons[d.id] = "登录已过期，重新登录后自动补传"
                            AppLog.w("UploadQueue", "← ${d.id} 凭证失效，保留待传")
                            break
                        }
                        stateMap[d.id] = STATE_FAILED
                        failReasons[d.id] = reason
                        AppLog.e("UploadQueue", "← ${d.id} 失败，耗时 ${cost}ms，原因：$reason")
                        // 连不上就别继续了，剩下的留到下次
                        if (fail >= 1 && reason.contains("连不上")) break
                        if (fail >= 3) break
                    }
                } finally {
                    release(d.id)
                }
            }
            // 传成功一批就顺手清理旧的已上传文件，别让本地越攒越大
            if (ok > 0) cleanup(ctx)
            AppLog.i("UploadQueue", "flush 结束：成功 $ok / 失败 $fail")
            ok to fail
        }
    }

    /**
     * 把一段草稿送出去：**AAC 分段逐段上传**（2026-12-06）。
     *
     * 三条路：
     *  ① 录音时已经按停顿切好段（files/segs/<id>/ 下的 .aac 文件）→ 从服务端已确认的第 ack 段接着传；
     *  ② 老草稿（上一版 APP 录的，比如 12-04 那段 22 分钟）→ 现场整段转 AAC，一段传完；
     *  ③ 转码失败 → 退回原来的 256KB 分片（PCM 直传），慢但不丢。
     *
     * 为什么不再看文件大小：22 分钟 WAV 42MB 走分片 165 片，一片长期失败就永远传不完；
     * 转成 AAC 32kbps 只有 5.3MB，切成 8~12 个自然段每段几百 KB，一次 POST 一段。
     */
    private suspend fun uploadDraft(ctx: Context, api: Api, d: Draft): Result<Unit> {
        val dir = segDir(ctx, d.id)
        var state = readSegState(dir)
        val durMs = if (d.durationMs > 0) d.durationMs else state.durMs
        // 时长未知就传 0，让服务端按文件大小估（传 1 会让「最近讲过」全变成 1 秒）
        val durSec = if (durMs > 0) (durMs / 1000).toInt().coerceAtLeast(1) else 0

        var files = dir.listFiles { f -> f.isFile && f.extension == "aac" }
            ?.sortedBy { it.name } ?: emptyList()

        // ② 老草稿 / 录音时没切成段：整段转一次 AAC，再按 3MB 切开
        if (files.isEmpty()) {
            val whole = File(dir, "whole.aac")
            dir.mkdirs()
            AppLog.i("UploadQueue", "${d.id} 没有分段，整段转 AAC（${d.wav.length() / 1024}KB WAV）")
            if (!AacEncoder.encodeFile(d.wav, whole)) {
                AppLog.w("UploadQueue", "${d.id} 转 AAC 失败，退回 PCM 分片直传")
                return fallbackChunked(api, d)
            }
            // 5.3MB 一次 POST 过隧道会被 502 掐断 —— 按 3MB 切成 2~3 段，
            // 服务端按序号拼回逐字节相同的整段。
            files = AacEncoder.splitAac(whole, dir, 0)
            whole.delete()
            if (files.isEmpty()) {
                AppLog.w("UploadQueue", "${d.id} 切段后为空，退回 PCM 分片直传")
                return fallbackChunked(api, d)
            }
            AppLog.i("UploadQueue", "${d.id} 转码完成：${files.size} 段，共 ${files.sumOf { it.length() } / 1024}KB")
            state = SegState(0, true, durMs)
            writeSegState(dir, state)
        }

        val total = files.size
        var ack = state.ack.coerceIn(0, total)
        if (total == 0) return Result.failure(Exception("没有可上传的音频段"))

        AppLog.i("UploadQueue", "${d.id} 分段上传：共 $total 段，服务端已确认 $ack 段")
        for (i in ack until total) {
            val f = files[i]
            // flush 只会拿到「不在录音中」的草稿，所以最后一段一定是最终段
            val isLast = i == total - 1
            var attempt = 0
            var ok = false
            var err = "未知原因"
            var ferr: Throwable? = null
            while (attempt < 3 && !ok) {
                attempt++
                val r = api.uploadAudioSegment(
                    file = f, recordedAt = d.recordedAt, durationSec = durSec,
                    uploadId = d.id, index = i, final = isLast,
                )
                r.fold(
                    onSuccess = {
                        ok = true
                        ack = i + 1
                        it.recordingId?.let { rid -> lastRecordingIds[d.id] = rid }
                        AppLog.i("UploadQueue", "  → 段 ${i + 1}/$total 已收（${f.length() / 1024}KB）")
                    },
                    onFailure = { ferr = it; err = it.message ?: "段上传失败" },
                )
                if (!ok) {
                    AppLog.w("UploadQueue", "  → 段 ${i + 1}/$total 第 $attempt 次失败：$err")
                    if (attempt < 3) kotlinx.coroutines.delay(if (attempt == 1) 800L else 2000L)
                }
            }
            writeSegState(dir, SegState(ack, true, durMs))
            if (!ok) {
                val code = (ferr as? ApiError)?.code ?: 0
                return Result.failure(
                    ApiError("第 ${i + 1}/$total 段没传上：$err（已传 $ack 段，下次接着传）", code)
                )
            }
        }
        return Result.success(Unit)
    }

    /** 兜底：转码失败时走老的 256KB 分片（慢，但比放弃强） */
    private suspend fun fallbackChunked(api: Api, d: Draft): Result<Unit> {
        val durSec = (d.durationMs / 1000).toInt().coerceAtLeast(1)
        val r = if (d.wav.length() > 1024 * 1024) {
            api.uploadAudioChunked(d.wav, d.recordedAt, durSec, d.id) { cur, total ->
                AppLog.i("UploadQueue", "  → 分片 $cur/$total")
            }
        } else {
            api.uploadAudio(d.wav, d.recordedAt, durSec)
        }
        return r.map { }
    }

    /** 是否有一轮 flush 正在跑（UI 用来避免重复提示） */
    fun isBusy(): Boolean = flushLock.isLocked

    /** 列表数据：所有未删除的草稿（含已上传保留的），按时间正序，带状态 */
    fun listDrafts(ctx: Context): List<DraftView> {
        val dir = draftsDir(ctx)
        val wavs = dir.listFiles { f -> f.isFile && f.extension == "wav" } ?: return emptyList()
        return wavs.filter { it.length() > 44 }.sortedByDescending { it.lastModified() }.map { wav ->
            val id = wav.nameWithoutExtension
            val meta = File(wav.parentFile, "$id.json")
            var recordedAt = nowIso()
            var dur = 0L
            if (meta.exists()) {
                runCatching {
                    val o = JSONObject(meta.readText(Charsets.UTF_8))
                    recordedAt = o.optString("recorded_at", recordedAt)
                    dur = o.optLong("duration_ms", 0L)
                }
            }
            // 2026-12-06：不再按大小判「等电脑」。大小不影响能不能传，只影响分几段。
            val state = getState(ctx, id)
            DraftView(Draft(id, wav, meta, recordedAt, dur), state, failReasons[id] ?: "")
        }
    }

    /** 单条重试（点「待上传」时用） */
    suspend fun retryOne(ctx: Context, draft: Draft): Result<Unit> = withContext(Dispatchers.IO) {
        if (!acquire(draft.id)) {
            AppLog.i("UploadQueue", "retryOne ${draft.id} 已经在传了，忽略这次重复点击")
            return@withContext Result.failure(Exception("这段正在上传，稍等一下"))
        }
        try {
            val api = Api(ctx)
            markUploading(draft.id)
            val t0 = System.currentTimeMillis()
            AppLog.i("UploadQueue", "retryOne → ${draft.id} | ${draft.wav.length()}B")
            val r = try {
                uploadDraft(ctx, api, draft)
            } catch (e: CancellationException) {
                stateMap[draft.id] = STATE_PENDING
                uploadingSince.remove(draft.id)
                AppLog.w("UploadQueue", "retryOne ${draft.id} 协程取消")
                throw e
            } catch (e: Exception) {
                val cost = System.currentTimeMillis() - t0
                AppLog.e("UploadQueue", "retryOne ${draft.id} 异常，耗时 ${cost}ms：${e.javaClass.name}: ${e.message}", e)
                stateMap[draft.id] = STATE_FAILED
                failReasons[draft.id] = e.message ?: "上传异常"
                return@withContext Result.failure(e)
            }
            val cost = System.currentTimeMillis() - t0
            if (r.isSuccess) {
                markDraftDone(ctx, draft.id)
                AppLog.i("UploadQueue", "retryOne ${draft.id} 成功，耗时 ${cost}ms")
                Result.success(Unit)
            } else {
                val e = r.exceptionOrNull() ?: Exception("上传失败")
                stateMap[draft.id] = STATE_FAILED
                failReasons[draft.id] = e.message ?: "上传失败"
                AppLog.e("UploadQueue", "retryOne ${draft.id} 失败，耗时 ${cost}ms：${e.message}")
                Result.failure(e)
            }
        } finally {
            release(draft.id)
        }
    }

    /** 段时长文案：优先用 meta 里的时长，缺失时按 PCM 字节估算（16kHz×2B） */
    fun durationLabel(d: Draft): String {
        val ms = if (d.durationMs > 0) d.durationMs else ((d.wav.length() - 44) / 32L)
        val sec = ms / 1000
        return if (sec >= 60) "${sec / 60}分${sec % 60}秒" else "${sec}秒"
    }

    /**
     * 清理已上传的旧录音：超过 24 小时 或 超出最近 5 段的部分。
     * 不删未上传的 —— 那是老人还没交出去的回忆。
     */
    fun cleanup(ctx: Context): Int {
        val dir = draftsDir(ctx)
        val uploaded = (dir.listFiles { f -> f.isFile && f.extension == "wav" } ?: return 0)
            .filter { isUploaded(ctx, it.nameWithoutExtension) }
            .sortedByDescending { it.lastModified() }

        val now = System.currentTimeMillis()
        val keepMs = RETAIN_DAYS * 24 * 3600_000L
        var removed = 0
        uploaded.forEachIndexed { idx, f ->
            val tooOld = now - f.lastModified() > keepMs
            val tooMany = idx >= RETAIN_MAX_UPLOADED
            if (tooOld || tooMany) {
                val id = f.nameWithoutExtension
                if (f.delete()) removed++
                File(f.parentFile, "$id.json").delete()
                clearMark(ctx, id)
            }
        }
        return removed
    }

    /** 已上传且仍在本地、可回放的段数 */
    fun keptCount(ctx: Context): Int {
        val files = draftsDir(ctx).listFiles { f -> f.isFile && f.extension == "wav" } ?: return 0
        return files.count { isUploaded(ctx, it.nameWithoutExtension) }
    }
}
