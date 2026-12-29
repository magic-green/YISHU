package com.yishu.memoir.net

import android.content.Context
import android.util.Base64
import com.yishu.memoir.App
import com.yishu.memoir.Config
import com.yishu.memoir.util.AppLog
import com.yishu.memoir.util.LocalCache
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.RandomAccessFile
import java.io.IOException
import java.util.concurrent.TimeUnit

/**
 * 后端接口封装。全部返回 Result<T>，失败原因已转成老人能看懂的中文。
 *
 * 鉴权：所有回忆录接口都带 X-Memoir-Token，后端按 token 强制归属 pair，
 * 前端传的 pair_id 只作显示，不再作为数据隔离依据。
 */
class Api(private val ctx: Context) {

    private val base: String = Config.baseUrl(ctx)
    private val token: String = Config.token(ctx)
    private val pairId: String = Config.pairId(ctx)
    private val client = App.instance.http
    /** 上传专用：读超时 90s（隧道上行慢，30s 会误判成「服务器没应答」） */
    private val uploadClient = App.instance.httpUpload

    // ── 手机本地那一份（断网也能看）──────────────────────────────
    /**
     * 每次拉成功就顺手把原始 JSON 存到手机，下次进页面先亮这一份。
     * 文件名带 pair_id：换账号登录不会串到别人的回忆。
     */
    private fun key(name: String): String = "${name}_p${pairId.ifBlank { "0" }}"

    private suspend fun saveRaw(name: String, json: JSONObject) = withContext(Dispatchers.IO) {
        LocalCache.put(ctx, key(name), json.toString())
    }

    /** 后端有的接口直接返裸数组（/recordings） */
    private suspend fun saveRawArray(name: String, arr: JSONArray) = withContext(Dispatchers.IO) {
        LocalCache.put(ctx, key(name), arr.toString())
    }

    private fun readRawArray(name: String): JSONArray? =
        LocalCache.get(ctx, key(name))?.let { runCatching { JSONArray(it) }.getOrNull() }

    private fun readRaw(name: String): JSONObject? =
        LocalCache.get(ctx, key(name))?.let { runCatching { JSONObject(it) }.getOrNull() }

    private fun savedAt(name: String): Long = LocalCache.stamp(ctx, key(name))

    /** id 里只允许这些字符，防止拼出跨目录的文件名 */
    private fun safeKey(raw: String): String =
        raw.replace(Regex("[^A-Za-z0-9_-]"), "_").take(64)

    // ── 通用 GET ────────────────────────────────────────────────
    private suspend fun getJson(path: String, withToken: Boolean = true): Result<JSONObject> =
        withContext(Dispatchers.IO) {
            val url = (base + path).toHttpUrlOrNull()
                ?: return@withContext Result.failure(ApiError("服务器地址格式不对：$base"))
            val req = Request.Builder().url(url).get().apply {
                if (withToken && token.isNotBlank()) header("X-Memoir-Token", token)
            }.build()
            try {
                client.newCall(req).execute().use { resp ->
                    val text = resp.body?.string().orEmpty()
                    if (!resp.isSuccessful) {
                        return@withContext Result.failure(ApiError(friendlyHttp(resp.code, text)))
                    }
                    Result.success(JSONObject(text))
                }
            } catch (e: IOException) {
                Result.failure(ApiError(friendlyNet(e)))
            } catch (e: Exception) {
                Result.failure(ApiError("数据解析失败：${e.message}"))
            }
        }

    /** 通用 GET，但后端返回的是裸数组（如 /recordings） */
    private suspend fun getArray(path: String): Result<JSONArray> = withContext(Dispatchers.IO) {
        val url = (base + path).toHttpUrlOrNull()
            ?: return@withContext Result.failure(ApiError("服务器地址格式不对：$base"))
        val req = Request.Builder().url(url).get().apply {
            if (token.isNotBlank()) header("X-Memoir-Token", token)
        }.build()
        try {
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    return@withContext Result.failure(
                        ApiError(friendlyHttp(resp.code, text), resp.code))
                }
                Result.success(JSONArray(text))
            }
        } catch (e: IOException) {
            Result.failure(ApiError(friendlyNet(e)))
        } catch (e: Exception) {
            Result.failure(ApiError("数据解析失败：${e.message}"))
        }
    }

    /** 通用 POST / PATCH（JSON 体）。纠错、状态变更、文字口述、批量确认都走这里 */
    private suspend fun sendJson(
        path: String,
        body: JSONObject,
        method: String = "POST",
    ): Result<JSONObject> = withContext(Dispatchers.IO) {
        if (token.isBlank()) {
            return@withContext Result.failure(ApiError("还没填上传凭证，去设置里填"))
        }
        val url = (base + path).toHttpUrlOrNull()
            ?: return@withContext Result.failure(ApiError("服务器地址格式不对：$base"))
        val payload = body.toString()
            .toRequestBody("application/json; charset=utf-8".toMediaType())
        val req = Request.Builder().url(url).method(method, payload)
            .header("X-Memoir-Token", token).build()
        try {
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                AppLog.i("Api", "$method $path → HTTP ${resp.code} | ${text.take(200)}")
                if (!resp.isSuccessful) {
                    return@withContext Result.failure(
                        ApiError(friendlyHttp(resp.code, text), resp.code))
                }
                Result.success(if (text.isBlank()) JSONObject() else JSONObject(text))
            }
        } catch (e: IOException) {
            Result.failure(ApiError(friendlyNet(e)))
        } catch (e: Exception) {
            Result.failure(ApiError("返回内容看不懂：${e.message}"))
        }
    }

    // ── 账号：注册 / 登录 ───────────────────────────────────────
    suspend fun account(username: String, password: String, register: Boolean): Result<LoginSession> =
        withContext(Dispatchers.IO) {
            val action = if (register) "register" else "login"
            val payload = JSONObject()
                .put("username", username.trim().lowercase())
                .put("password", password)
                .toString()
                .toRequestBody("application/json; charset=utf-8".toMediaType())
            // 登录专用短超时：公网 Cloudflare 被当前 Wi-Fi 掐断时能尽快回退局域网网关
            val loginClient = client.newBuilder()
                .connectTimeout(3, TimeUnit.SECONDS)
                .readTimeout(8, TimeUnit.SECONDS)
                .writeTimeout(8, TimeUnit.SECONDS)
                .callTimeout(10, TimeUnit.SECONDS)
                .build()
            var lastErr: ApiError? = null
            for (candidate in Config.loginBaseCandidates(ctx)) {
                val url = (candidate + "/api/ai/memoir/account/$action").toHttpUrlOrNull()
                if (url == null) {
                    lastErr = ApiError("服务器地址格式不对：$candidate")
                    continue
                }
                val req = Request.Builder().url(url).post(payload).build()
                try {
                    loginClient.newCall(req).execute().use { resp ->
                        val text = resp.body?.string().orEmpty()
                        if (!resp.isSuccessful) {
                            // 能收到 HTTP 错误说明服务器通了，直接告诉用户原因，不再换线
                            return@withContext Result.failure(ApiError(friendlyHttp(resp.code, text), resp.code))
                        }
                        val o = JSONObject(text)
                        val t = o.optString("token", "")
                        if (t.isBlank()) {
                            return@withContext Result.failure(ApiError("服务器没有返回凭证"))
                        }
                        AppLog.i("Api", "登录线路：$candidate")
                        return@withContext Result.success(LoginSession(
                            username = o.optString("username", username.trim()),
                            displayName = o.optString("display_name", username.trim()),
                            token = t,
                            pairId = o.optInt("pair_id"),
                            usedBase = candidate,
                        ))
                    }
                } catch (e: IOException) {
                    lastErr = ApiError(friendlyNet(e))
                    AppLog.w("Api", "线路不通 $candidate：${e.message}，换下一条")
                } catch (e: Exception) {
                    lastErr = ApiError("登录数据解析失败：${e.message}")
                }
            }
            Result.failure(lastErr ?: ApiError("连不上服务器，检查网络或服务器地址"))
        }

    // ── 配置自检 ────────────────────────────────────────────────
    suspend fun profile(): Result<Profile> {
        val r = getJson("/api/ai/memoir/app/profile", withToken = true)
        return r.mapCatching { o ->
            val a = o.optJSONObject("app")
            val u = o.optJSONObject("usage") ?: JSONObject()
            Profile(
                app = a?.let {
                    AppBrief(
                        id = it.str("id"),
                        appName = it.str("app_name"),
                        userName = it.str("user_name"),
                        pairId = it.optInt("pair_id"),
                        llmLane = it.str("llm_lane"),
                    )
                },
                usage = Usage(
                    recordings = u.optInt("recordings"),
                    events = u.optInt("events"),
                    people = u.optInt("people"),
                ),
                llmEnabled = o.optBoolean("llm_enabled", false),
            )
        }
    }

    /**
     * 「上次讲到哪」— 口述连续性上下文。
     * 失败时返回空卡片而不是报错：这只是锦上添花的引导，不能挡住录音主流程。
     */
    // ── 采访引导：开场白 / 话题 / 实时字幕 / 语音播报 ──────────────
    private fun parseInterviewTopic(o: JSONObject?): InterviewTopic? {
        if (o == null) return null
        val title = o.str("title").trim()
        if (title.isBlank()) return null
        return InterviewTopic(
            id = o.str("id"),
            title = title,
            question = o.str("question"),
            hint = o.str("hint"),
            reason = o.str("reason"),
            status = o.str("status").ifBlank { "active" },
        )
    }

    private fun parseInterviewSession(o: JSONObject): InterviewSession {
        val alts = o.optJSONArray("alternatives")?.let { arr ->
            (0 until arr.length()).mapNotNull { parseInterviewTopic(arr.optJSONObject(it)) }
        }.orEmpty()
        val hist = o.optJSONArray("history")?.let { arr ->
            (0 until arr.length()).mapNotNull { i ->
                val e = arr.optJSONObject(i) ?: return@mapNotNull null
                InterviewLine(e.str("role"), e.str("text"), e.str("at"))
            }
        }.orEmpty()
        val done = o.optJSONArray("done_titles")?.let { arr ->
            (0 until arr.length()).map { arr.optString(it) }
        }.orEmpty()
        return InterviewSession(
            pairId = o.optInt("pair_id"),
            displayName = o.str("display_name").ifBlank { "您" },
            firstTime = o.optBoolean("first_time", false),
            opening = o.str("opening"),
            speakText = o.str("speak_text"),
            confirmText = o.str("confirm_text").ifBlank { "这个话题您讲完了吗？讲完了我就问下一个。" },
            current = parseInterviewTopic(o.optJSONObject("current")),
            alternatives = alts,
            doneTitles = done,
            history = hist,
            updatedAt = o.str("updated_at"),
            nextSpeak = o.str("next_speak"),
        )
    }

    private suspend fun interviewPost(path: String, body: JSONObject): Result<InterviewSession> {
        val r = sendJson(path, body)
        r.onSuccess { saveRaw("interview_session", it) }
        return r.mapCatching { parseInterviewSession(it) }
    }

    suspend fun interviewSession(): Result<InterviewSession> {
        val r = getJson("/api/ai/memoir/app/interview/session", withToken = true)
        r.onSuccess { saveRaw("interview_session", it) }
        return r.mapCatching { parseInterviewSession(it) }
    }

    fun interviewSessionCached(): InterviewSession? =
        readRaw("interview_session")?.let { runCatching { parseInterviewSession(it) }.getOrNull() }

    suspend fun interviewDone(topicId: String?): Result<InterviewSession> =
        interviewPost("/api/ai/memoir/app/interview/topic/done",
            JSONObject().apply { if (!topicId.isNullOrBlank()) put("topic_id", topicId) })

    suspend fun interviewKeep(): Result<InterviewSession> =
        interviewPost("/api/ai/memoir/app/interview/topic/keep", JSONObject())

    suspend fun interviewRefresh(): Result<InterviewSession> =
        interviewPost("/api/ai/memoir/app/interview/suggestions/refresh", JSONObject())

    suspend fun interviewDialogue(role: String, text: String): Result<InterviewSession> =
        interviewPost("/api/ai/memoir/app/interview/dialogue",
            JSONObject().put("role", role).put("text", text))

    suspend fun interviewTts(text: String): Result<InterviewTts> =
        sendJson("/api/ai/memoir/app/interview/tts", JSONObject().put("text", text)).mapCatching { o ->
            val segs = o.optJSONArray("segments")?.let { arr ->
                (0 until arr.length()).mapNotNull { i ->
                    val e = arr.optJSONObject(i) ?: return@mapNotNull null
                    TtsSegment(e.str("text"), e.optLong("start_ms"), e.optLong("end_ms"))
                }
            }.orEmpty()
            InterviewTts(
                ok = o.optBoolean("ok", false),
                audio = o.optString("audio", ""),
                mime = o.optString("mime", "audio/wav"),
                durationMs = o.optInt("duration_ms"),
                segments = segs,
                cached = o.optBoolean("cached", false),
                error = o.optString("error", ""),
            )
        }

    suspend fun interviewAsr(wav: ByteArray): Result<InterviewAsr> =
        sendJson("/api/ai/memoir/app/interview/asr_json", JSONObject()
            .put("audio_base64", Base64.encodeToString(wav, Base64.NO_WRAP))
            .put("format", "wav")
        ).mapCatching { o ->
            InterviewAsr(o.optString("text", "").trim(), o.optString("error", ""), o.optInt("elapsed_ms"))
        }

    suspend fun continuation(): Result<Continuation> {
        return getJson("/api/ai/memoir/app/continuation", withToken = true).mapCatching { o ->
            val last = o.optJSONObject("last")?.let {
                Continuation.LastRecord(
                    id = it.str("id"),
                    recordedAt = it.str("recorded_at"),
                    timeLabel = it.str("time_label"),
                    duration = it.optInt("duration"),
                    chars = it.optInt("chars"),
                    lastWords = it.str("last_words"),
                )
            }
            val threads = o.optJSONArray("open_threads")?.let { arr ->
                (0 until arr.length()).map { arr.optString(it) }.filter { it.isNotBlank() }
            }.orEmpty()
            val pending = o.optJSONArray("pending_events")?.let { arr ->
                (0 until arr.length()).mapNotNull { i ->
                    arr.optJSONObject(i)?.let { e ->
                        Continuation.PendingThread(
                            id = e.str("id"),
                            summary = e.str("summary"),
                            timeLabel = e.str("time_label"),
                            chapter = e.str("chapter"),
                        )
                    }
                }
            }.orEmpty()
            // 最近记录进来的几件事：首页这张卡主要就靠它（owner 2026-11-30：
            // 「适合多列几个最近记录的事件，而不是原文」）
            val recent = o.optJSONArray("recent_events")?.let { arr ->
                (0 until arr.length()).mapNotNull { i ->
                    arr.optJSONObject(i)?.let { e ->
                        val summary = e.str("summary").trim()
                        if (summary.isBlank()) null
                        else Continuation.RecentEvent(
                            id = e.str("id"),
                            summary = summary,
                            timeLabel = e.str("time_label"),
                            chapter = e.str("chapter"),
                            pending = e.optBoolean("pending", false),
                        )
                    }
                }
            }.orEmpty()
            Continuation(
                hasLast = o.optBoolean("has_last", false),
                last = last,
                openThreads = threads,
                pendingEvents = pending,
                recentEvents = recent,
                hint = o.str("hint"),
            )
        }
    }

    // ── APP 核心闭环：盘点 + 自传结构（2026-11-25）────────────────

    /** 已讲/没讲完/还空着清单；refresh=true 触发一次主动整理入队 */
    suspend fun coverage(refresh: Boolean = false): Result<Coverage> {
        val q = if (refresh) "?refresh=true" else ""
        val r = getJson("/api/ai/memoir/app/coverage$q", withToken = true)
        r.getOrNull()?.let { saveRaw("coverage", it) }
        return r.mapCatching { o -> parseCoverage(o) }
    }

    /** 断网也能查「说过什么、没说过什么」—— 这是 APP 的核心功能之一 */
    fun coverageCached(): Coverage? = readRaw("coverage")?.let { o ->
        runCatching { parseCoverage(o) }.getOrNull()
    }

    fun coverageCachedAt(): Long = savedAt("coverage")

    private fun parseCoverage(o: JSONObject): Coverage {
        val sum = o.optJSONObject("summary") ?: JSONObject()
        val spoken = o.optJSONArray("spoken")?.let { arr ->
            (0 until arr.length()).mapNotNull { i ->
                arr.optJSONObject(i)?.let { g ->
                    val evs = g.optJSONArray("events")?.let { ea ->
                        (0 until ea.length()).mapNotNull { j ->
                            ea.optJSONObject(j)?.let { e ->
                                CoverageEvent(e.str("id"), e.str("summary"),
                                    e.str("time_label"), e.str("chapter"))
                            }
                        }
                    }.orEmpty()
                    CoverageGroup(g.str("key"), g.str("title"), g.optInt("count"), evs)
                }
            }
        }.orEmpty()
        val unfinished = o.optJSONArray("unfinished")?.let { arr ->
            (0 until arr.length()).mapNotNull { i ->
                arr.optJSONObject(i)?.let { e ->
                    CoverageEvent(e.str("id"), e.str("summary"),
                        e.str("time_label"), e.str("chapter"))
                }
            }
        }.orEmpty()
        val blanks = o.optJSONArray("blank_years")?.let { arr ->
            (0 until arr.length()).mapNotNull { i ->
                arr.optJSONObject(i)?.let { b ->
                    BlankYear(b.str("key"), b.str("title"), b.str("hint"))
                }
            }
        }.orEmpty()
        val promise = o.optJSONObject("next_promise") ?: JSONObject()
        val threads = promise.optJSONArray("open_threads")?.let { arr ->
            (0 until arr.length()).map { arr.optString(it) }.filter { it.isNotBlank() }
        }.orEmpty()
        return Coverage(
            spokenCount = sum.optInt("spoken_count"),
            unfinishedCount = sum.optInt("unfinished_count"),
            blankCount = sum.optInt("blank_count"),
            headline = sum.str("headline"),
            spoken = spoken, unfinished = unfinished, blankYears = blanks,
            promiseWords = promise.str("last_words"), openThreads = threads,
            refreshTriggered = o.optInt("refresh_triggered"),
        )
    }

    /** 按现有事件生成自传结构建议（不落库） */
    /**
     * 排结构建议。order=topic 按话题整理；order=recorded 按语音录入顺序
     * （2026-12-01 owner 要的选项：分类之后反而没有他口述本身连贯）。
     */
    suspend fun outlineSuggest(order: String = "topic"): Result<Outline> =
        getJson("/api/ai/memoir/app/outline/suggest?order=$order", withToken = true)
            .mapCatching { parseOutline(it) }

    /** 保存用户编辑后的结构（旧版不删） */
    suspend fun outlineSave(
        outline: Outline, status: String = "draft", note: String = "",
    ): Result<OutlineVersion> = sendJson(
        "/api/ai/memoir/app/outline/save",
        JSONObject()
            .put("outline", outlineToJson(outline))
            .put("title", outline.title)
            .put("status", status)
            .put("note", note),
    ).mapCatching { parseOutlineVersion(it) }

    /** 读最新的结构（confirmedOnly=true 只读已确认的） */
    suspend fun outlineLatest(confirmedOnly: Boolean = false): Result<OutlineVersion?> {
        val q = if (confirmedOnly) "?confirmed_only=true" else ""
        return getJson("/api/ai/memoir/app/outline/latest$q", withToken = true).mapCatching { o ->
            o.optJSONObject("outline")?.let { parseOutlineVersion(it) }
        }
    }

    /** 所有历史结构版本 */
    suspend fun outlineVersions(): Result<List<OutlineVersion>> =
        getJson("/api/ai/memoir/app/outline/versions", withToken = true).mapCatching { o ->
            val arr = o.optJSONArray("items") ?: org.json.JSONArray()
            (0 until arr.length()).mapNotNull { i -> arr.optJSONObject(i)?.let { parseOutlineVersion(it) } }
        }

    /** 按结构逐篇生成整本自传（入队后台跑） */
    suspend fun outlineGenerate(
        outlineId: String?, outline: Outline?, style: String = "spoken",
    ): Result<JobBrief> {
        val body = JSONObject().put("style", style).put("use_style", true)
        if (outlineId != null) body.put("outline_id", outlineId)
        if (outline != null) body.put("outline", outlineToJson(outline))
        return sendJson("/api/ai/memoir/app/outline/generate", body).mapCatching { o ->
            parseJob(o.optJSONObject("job") ?: JSONObject())
        }
    }

    /** 设置页自检用：任意地址 + 任意 token（不读当前配置） */
    suspend fun probe(baseUrl: String, tokenIn: String): Result<Profile> = withContext(Dispatchers.IO) {
        val url = (baseUrl.trimEnd('/') + "/api/ai/memoir/app/profile").toHttpUrlOrNull()
            ?: return@withContext Result.failure(ApiError("地址格式不对"))
        val req = Request.Builder().url(url).get()
            .header("X-Memoir-Token", tokenIn).build()
        try {
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    return@withContext Result.failure(
                        ApiError(friendlyHttp(resp.code, text), resp.code))
                }
                val o = JSONObject(text)
                val a = o.optJSONObject("app")
                val u = o.optJSONObject("usage") ?: JSONObject()
                Result.success(
                    Profile(
                        app = a?.let {
                            AppBrief(
                                it.str("id"), it.str("app_name"), it.str("user_name"),
                                it.optInt("pair_id"), it.str("llm_lane"),
                            )
                        },
                        usage = Usage(u.optInt("recordings"), u.optInt("events"), u.optInt("people")),
                        llmEnabled = o.optBoolean("llm_enabled", false),
                    )
                )
            }
        } catch (e: IOException) {
            Result.failure(ApiError(friendlyNet(e)))
        } catch (e: Exception) {
            Result.failure(ApiError("解析失败：${e.message}"))
        }
    }

    // ── 上传录音 ────────────────────────────────────────────────
    suspend fun uploadAudio(file: File, recordedAt: String, durationSec: Int): Result<UploadResult> =
        withContext(Dispatchers.IO) {
            if (token.isBlank()) return@withContext Result.failure(ApiError("还没填上传凭证，去设置里填"))
            val url = (base + "/api/ai/memoir/app/upload/audio").toHttpUrlOrNull()
                ?.newBuilder()
                ?.addQueryParameter("recorded_at", recordedAt)
                ?.addQueryParameter("duration", durationSec.toString())
                ?.build()
                ?: return@withContext Result.failure(ApiError("服务器地址格式不对：$base"))

            val body = MultipartBody.Builder().setType(MultipartBody.FORM)
                .addFormDataPart("file", file.name, file.asRequestBody("audio/wav".toMediaType()))
                .build()
            val req = Request.Builder().url(url).post(body)
                .header("X-Memoir-Token", token).build()

            AppLog.i("Api", "uploadAudio POST ${url} | file=${file.name} ${file.length()}B | tokenLen=${token.length}")
            try {
                uploadClient.newCall(req).execute().use { resp ->
                    val text = resp.body?.string().orEmpty()
                    AppLog.i("Api", "uploadAudio 响应 HTTP ${resp.code} | body=${text.take(300)}")
                    if (!resp.isSuccessful) {
                        return@withContext Result.failure(ApiError(friendlyHttp(resp.code, text)))
                    }
                    val o = JSONObject(text)
                    val rid = o.str("recording_id")
                    // 只看 HTTP 200 会「假成功」：服务端必须给出真实记录号
                    if (rid.isBlank()) {
                        AppLog.e("Api", "uploadAudio 假成功：HTTP 200 但没有 recording_id，body=$text")
                        return@withContext Result.failure(
                            ApiError("服务器说成功但没给记录号，可能没真存上，稍后重试")
                        )
                    }
                    AppLog.i("Api", "uploadAudio OK recording_id=$rid chars=${o.optInt("chars")}")
                    Result.success(
                        UploadResult(
                            recordingId = rid,
                            chars = o.optInt("chars"),
                            asrEngine = o.optString("asr_engine").ifBlank { null },
                            note = o.optString("note").ifBlank { null },
                        )
                    )
                }
            } catch (e: IOException) {
                AppLog.e("Api", "uploadAudio 网络异常 ${e.javaClass.name}: ${e.message}", e)
                Result.failure(ApiError(friendlyNet(e)))
            } catch (e: Exception) {
                AppLog.e("Api", "uploadAudio 异常 ${e.javaClass.name}: ${e.message}", e)
                Result.failure(ApiError("上传返回异常：${e.message}"))
            }
        }

    /**
     * 长录音分片上传：每片 256KB 逐片 POST，绕开 Cloudflare 对大 body 的 502。
     *
     * 2026-11-26 修掉三个致命问题（「两段录音始终传不上去」的根因）：
     *  ① 原来 `file.readBytes()` 把整段读进内存：57MB 文件＝57MB 堆，还要再 copy 一份分片，
     *    手机直接 OutOfMemoryError 崩（`crash_log.txt` 有据，1.0.1 上午 10:03）。现在还按片 seek 读，
     *    常驻内存只有一片。
     *  ② 原来任一片失败就整段从第 0 片重来。57MB/256KB＝226 片，在百 KB/s 的隧道上必然中途断，
     *    断了就永远传不完。现在先问服务端进度（next_index），接着上次的片继续。
     *  ③ 服务端已拼好（status=done）就直接算成功，不再重传 —— 这样也不会再出现
     *    「同一段录音变成 6 条 54MB 记录」。
     */
    suspend fun uploadAudioChunked(
        file: File,
        recordedAt: String,
        durationSec: Int,
        uploadId: String,
        chunkBytes: Int = 256 * 1024,
        onProgress: ((Int, Int) -> Unit)? = null,
    ): Result<UploadResult> = withContext(Dispatchers.IO) {
        if (token.isBlank()) return@withContext Result.failure(ApiError("还没填上传凭证，去设置里填"))
        val url = (base + "/api/ai/memoir/app/upload/chunk").toHttpUrlOrNull()
            ?: return@withContext Result.failure(ApiError("服务器地址格式不对：$base"))
        // 🔴 2026-11-30：录音不再有 30 分钟上限，一段可能两三个小时（几百 MB）。
        // 固定 256KB 切片会把片数顶到 2000 上限直接报「切不了片」，所以按文件大小放大片大小，
        // 保证片数永远在 2000 以内（对齐到 256KB 的整数倍，别切出零头）。
        val perChunk = (file.length() + 1999) / 2000                 // 每片至少这么大
        val aligned = ((perChunk + 262143) / 262144) * 262144        // 向上对齐到 256KB
        val chunkSize = maxOf(chunkBytes.toLong(), aligned).toInt()
        val totalInt = ((file.length() + chunkSize - 1) / chunkSize).toInt()
        if (totalInt < 1 || totalInt > 2000) {
            return@withContext Result.failure(ApiError("录音太大，切不了片"))
        }

        // ── ① 先问服务端到哪了：已拼好就复用，没拼好就续传 ──────────────
        var start = 0
        val st = chunkStatus(uploadId, totalInt)
        if (st != null) {
            if (st.optString("status") == "done") {
                val rid = st.str("recording_id")
                if (rid.isNotBlank()) {
                    AppLog.i("Api", "分片 服务端已拼好，复用 recording_id=$rid（不再重复上传）")
                    return@withContext Result.success(
                        UploadResult(
                            recordingId = rid,
                            chars = st.optInt("chars"),
                            asrEngine = st.str("asr_engine").ifBlank { null },
                            note = "这段录音之前已经传完，本次直接复用",
                        )
                    )
                }
            }
            val n = st.optInt("next_index", 0)
            if (n in 0 until totalInt) start = n
        }
        if (start > 0) {
            AppLog.i("Api", "分片 从第 ${start + 1}/$totalInt 片续传（前 $start 片服务端已有）")
        }

        var last: UploadResult? = null
        try {
            RandomAccessFile(file, "r").use { raf ->
                val len = raf.length()
                for (i in start until totalInt) {
                    val from = i.toLong() * chunkSize
                    val want = minOf(chunkSize.toLong(), len - from).toInt()
                    if (want <= 0) break
                    // 只把这一片读进内存（上一版在这里整段 readBytes()，57MB 直接 OOM）
                    val part = ByteArray(want)
                    raf.seek(from)
                    raf.readFully(part)

                    var attempt = 0
                    var ok = false
                    var lastErr = "未知原因"
                    while (attempt < 3 && !ok) {
                        attempt++
                        val body = MultipartBody.Builder().setType(MultipartBody.FORM)
                            .addFormDataPart(
                                "file", "${file.name}.part$i",
                                part.toRequestBody("application/octet-stream".toMediaType()),
                            )
                            .build()
                        val req = url.newBuilder()
                            .addQueryParameter("upload_id", uploadId)
                            .addQueryParameter("index", i.toString())
                            .addQueryParameter("total", totalInt.toString())
                            .addQueryParameter("recorded_at", recordedAt)
                            .addQueryParameter("duration", durationSec.toString())
                            .addQueryParameter("filename", file.name)
                            .build()
                            .let {
                                Request.Builder().url(it).post(body)
                                    .header("X-Memoir-Token", token).build()
                            }
                        try {
                            uploadClient.newCall(req).execute().use { resp ->
                                val text = resp.body?.string().orEmpty()
                                if (!resp.isSuccessful) {
                                    lastErr = "分片 ${i + 1}/$totalInt 失败：HTTP ${resp.code}"
                                } else {
                                    ok = true
                                    val o = JSONObject(text)
                                    if (o.optString("status") == "done") {
                                        val rid = o.str("recording_id")
                                        if (rid.isBlank()) {
                                            lastErr = "服务端拼好了但没给记录号"
                                            ok = false
                                        } else {
                                            last = UploadResult(
                                                recordingId = rid,
                                                chars = o.optInt("chars"),
                                                asrEngine = o.str("asr_engine").ifBlank { null },
                                                note = o.str("note").ifBlank { null },
                                            )
                                        }
                                    }
                                }
                            }
                        } catch (e: IOException) {
                            lastErr = friendlyNet(e)
                        }
                        if (!ok) {
                            AppLog.w("Api", "分片 ${i + 1}/$totalInt 第 $attempt 次失败：$lastErr")
                            if (attempt < 3) Thread.sleep(if (attempt == 1) 800L else 2000L)
                        }
                    }
                    if (!ok) {
                        // 已经传上去的片服务端都留着，下次从第 ${i+1} 片接着传
                        return@withContext Result.failure(
                            ApiError("$lastErr（已传 $i/$totalInt 片，下次自动接着传）")
                        )
                    }
                    onProgress?.invoke(i + 1, totalInt)
                }
            }
            val done = last
            if (done == null) {
                Result.failure(ApiError("分片传完了但没收到完成回执"))
            } else {
                Result.success(done)
            }
        } catch (e: IOException) {
            Result.failure(ApiError(friendlyNet(e)))
        } catch (e: Exception) {
            Result.failure(ApiError("分片上传异常：${e.message}"))
        }
    }

    /** 服务端的分片进度；查不到就返回 null（当成从头传，不影响主流程） */
    private suspend fun chunkStatus(uploadId: String, total: Int): JSONObject? =
        getJson("/api/ai/memoir/app/upload/chunk/status?upload_id=$uploadId&total=$total").getOrNull()

    // ── 边录边传：按停顿切段（2026-12-06）──────────────────────────
    /**
     * 传一段 AAC（ADTS）。
     *
     * 和分片上传的区别：
     *   分片 = 一整段录音机械切 256KB，全齐才拼 → 20 分钟 150 片，断一片永远传不完；
     *   分段 = 按口述的自然停顿切，每段几百 KB，录音还没结束就在传，断了只补那一段。
     *
     * @param final true 表示这是最后一段，服务端收到就把该 uploadId 下所有段按序拼成整段、
     *              落库、入队转写，返回 recording_id。
     * @return [SegmentAck]；final=true 且成功时 recordingId 才有值
     */
    suspend fun uploadAudioSegment(
        file: File,
        recordedAt: String,
        durationSec: Int,
        uploadId: String,
        index: Int,
        final: Boolean,
    ): Result<SegmentAck> = withContext(Dispatchers.IO) {
        if (token.isBlank()) return@withContext Result.failure(ApiError("还没填上传凭证，去设置里填"))
        val url = (base + "/api/ai/memoir/app/upload/segment").toHttpUrlOrNull()
            ?.newBuilder()
            ?.addQueryParameter("upload_id", uploadId)
            ?.addQueryParameter("index", index.toString())
            ?.addQueryParameter("final", if (final) "1" else "0")
            ?.addQueryParameter("recorded_at", recordedAt)
            ?.addQueryParameter("duration", durationSec.toString())
            ?.addQueryParameter("filename", file.name)
            ?.build()
            ?: return@withContext Result.failure(ApiError("服务器地址格式不对：$base"))

        val body = MultipartBody.Builder().setType(MultipartBody.FORM)
            .addFormDataPart("file", file.name, file.asRequestBody("audio/aac".toMediaType()))
            .build()
        val req = Request.Builder().url(url).post(body)
            .header("X-Memoir-Token", token).build()

        try {
            uploadClient.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    AppLog.w("Api", "段 $index 失败 HTTP ${resp.code} | ${text.take(200)}")
                    return@withContext Result.failure(ApiError(friendlyHttp(resp.code, text)))
                }
                val o = JSONObject(text)
                val st = o.optString("status")
                val rid = o.str("recording_id")
                if (final && st == "done" && rid.isBlank()) {
                    // 和整段上传同一条铁律：HTTP 200 但没有记录号 = 假成功
                    return@withContext Result.failure(ApiError("服务器说拼好了但没给记录号，稍后重试"))
                }
                AppLog.i("Api", "段 $index/$uploadId 已收 | final=$final | status=$st | file=${file.length()}B")
                Result.success(
                    SegmentAck(
                        index = index, done = st == "done",
                        recordingId = rid.ifBlank { null },
                        chars = o.optInt("chars"),
                        note = o.str("note").ifBlank { null },
                    )
                )
            }
        } catch (e: IOException) {
            Result.failure(ApiError(friendlyNet(e)))
        } catch (e: Exception) {
            Result.failure(ApiError("上传音频段异常：${e.message}"))
        }
    }

    /** 问服务端这段已经收到几段（断点续传用） */
    private suspend fun segmentStatus(uploadId: String): JSONObject? =
        getJson("/api/ai/memoir/app/upload/segment/status?upload_id=$uploadId").getOrNull()

    // ── 时间线 ──────────────────────────────────────────────────
    /**
     * @param sort "time"=按故事里的年代（时间线用）；"recent"=按最近讲的倒序
     *   （记录页「最近讲过的事」、图谱页事件视图用，2026-11-26 新增）
     */
    suspend fun timeline(
        includePending: Boolean = true,
        limit: Int = 300,
        sort: String = "time",
    ): Result<List<MemoirEvent>> {
        val pending = if (includePending) "&include_pending=true" else "&status=confirmed"
        val s = if (sort == "recent") "&sort=recent" else ""
        val r = getJson("/api/ai/memoir/timeline?pair_id=$pairId&limit=$limit$pending$s")
        // 只给「整份列表」建缓存：limit=2 这种小组查询不必单独存一份
        if (limit >= 100) {
            r.getOrNull()?.let { saveRaw(if (sort == "recent") "timeline_recent" else "timeline", it) }
        }
        return r.mapCatching { o -> parseEventArray(o.optJSONArray("items") ?: JSONArray()) }
    }

    /** 断网时读上一次存下来的时间线；没存过返回 null */
    fun timelineCached(): List<MemoirEvent>? = readRaw("timeline")?.let { o ->
        runCatching { parseEventArray(o.optJSONArray("items") ?: JSONArray()) }.getOrNull()
    }

    fun timelineCachedAt(): Long = savedAt("timeline")

    /** 断网时读「最近讲的」那一份（记录页 / 图谱页共用） */
    fun timelineRecentCached(): List<MemoirEvent>? = readRaw("timeline_recent")?.let { o ->
        runCatching { parseEventArray(o.optJSONArray("items") ?: JSONArray()) }.getOrNull()
    }

    fun timelineRecentCachedAt(): Long = savedAt("timeline_recent")

    /** 事件详情：列表接口不带正文与原话，展开时才拉 */
    suspend fun eventDetail(eventId: String): Result<MemoirEvent> {
        val r = getJson("/api/ai/memoir/events/$eventId")
        r.getOrNull()?.let { saveRaw("ev_${safeKey(eventId)}", it) }
        return r.mapCatching { o -> parseEvent(o, detail = true) }
    }

    /**
     * 展开过的这条，正文原话都留在手机上。
     * 断网再点开同一件事，照样能看到当时是怎么说的 —— 这是给老人看的，
     * 「点了什么都没有」比「少一段字」更让人心慌。
     */
    fun eventDetailCached(eventId: String): MemoirEvent? =
        readRaw("ev_${safeKey(eventId)}")?.let { o ->
            runCatching { parseEvent(o, detail = true) }.getOrNull()
        }

    // ── 纠错 / 确认 / 作废 ──────────────────────────────────────
    /**
     * 纠错：只传改过的那几项（后端只认 EventPatch 里的字段，没传的保持原样）。
     * 空值不要传 —— 传 "" 会把原话清空。
     */
    suspend fun patchEvent(eventId: String, changes: Map<String, String>): Result<MemoirEvent> {
        val body = JSONObject()
        changes.forEach { (k, v) ->
            if (v.isBlank()) return@forEach
            // 人物是数组：后端按人名/叫法命中别名并重建关联，不能当普通字符串发
            if (k == "people") {
                val arr = JSONArray()
                v.split('、', '，', ',', ';').map { it.trim() }
                    .filter { it.isNotEmpty() }
                    .forEach { arr.put(it) }
                body.put(k, arr)
            } else if (k == "place_name" && (v == "无" || v == "没有")) {
                // 用户想清掉地点：后端收到空串会置 place_id=NULL
                body.put(k, "")
            } else {
                body.put(k, v)
            }
        }
        if (body.length() == 0) return Result.failure(ApiError("没有改动"))
        return sendJson("/api/ai/memoir/events/$eventId", body, method = "PATCH")
            .mapCatching { parseEvent(it, detail = true) }
    }

    /** status: confirmed（确认）/ archived（作废）/ pending / conflict */
    suspend fun setEventStatus(eventId: String, status: String): Result<MemoirEvent> =
        sendJson(
            "/api/ai/memoir/events/$eventId/status",
            JSONObject().put("status", status),
        ).mapCatching { parseEvent(it, detail = true) }

    /** 批量确认：把机器抽出来还没认的 pending 一次认下来；返回实际更新条数 */
    suspend fun bulkStatus(
        status: String = "confirmed",
        eventIds: List<String>? = null,
    ): Result<Int> {
        val body = JSONObject()
            .put("pair_id", pairId.toIntOrNull() ?: 1)
            .put("status", status)
        if (eventIds.isNullOrEmpty()) body.put("only_pending", true)
        else body.put("event_ids", JSONArray(eventIds))
        return sendJson("/api/ai/memoir/events/bulk-status", body)
            .mapCatching { it.optInt("updated") }
    }

    // ── 名词纠错（2026-11-28）──────────────────────────────────
    /**
     * 先看影响面：这个词出现在多少条事件里、是不是某个人名/地名。
     * owner 要的「通用名词纠错」——一个词一次改全，不是逐条改。
     */
    suspend fun termPreview(old: String): Result<TermHit> =
        sendJson("/api/ai/memoir/app/event/term/preview", JSONObject().put("old", old.trim()))
            .mapCatching { o ->
                TermHit(
                    old = o.optString("old"),
                    events = o.optInt("events"),
                    people = o.optJSONArray("people")?.let { a ->
                        (0 until a.length()).map { a.optString(it) }
                    }.orEmpty(),
                    places = o.optJSONArray("places")?.let { a ->
                        (0 until a.length()).map { a.optString(it) }
                    }.orEmpty(),
                    samples = o.optJSONArray("samples")?.let { a ->
                        (0 until a.length()).mapNotNull { a.optJSONObject(it)?.optString("summary") }
                    }.orEmpty(),
                )
            }

    /** 真改：人名/地名改名（重名合并）+ 事件正文里的叫法一起换 */
    suspend fun termReplace(old: String, new: String): Result<TermResult> =
        sendJson(
            "/api/ai/memoir/app/event/term/replace",
            JSONObject().put("old", old.trim()).put("new", new.trim()),
        ).mapCatching { o ->
            TermResult(
                events = o.optInt("events"),
                peopleRenamed = o.optInt("people_renamed"),
                peopleMerged = o.optInt("people_merged"),
                placesRenamed = o.optInt("places_renamed"),
                placesMerged = o.optInt("places_merged"),
            )
        }

    // ── 文字口述（说不出口的时候用写的）────────────────────────
    /**
     * kind=memoir：当回忆素材，进时间线（会排队做事件抽取）
     * kind=style_sample：只当文笔训练样本，不进时间线（以前写的日记/文章搬进来用这个）
     */
    suspend fun uploadText(
        text: String,
        recordedAt: String? = null,
        kind: String = "memoir",
        title: String? = null,
    ): Result<TextUpload> {
        val body = JSONObject().put("text", text).put("kind", kind)
        if (!recordedAt.isNullOrBlank()) body.put("recorded_at", recordedAt)
        if (!title.isNullOrBlank()) body.put("title", title)
        return sendJson("/api/ai/memoir/app/upload/text", body).mapCatching { o ->
            val rid = o.str("recording_id")
            // 假成功检测：memoir 必须给出记录号，否则等于没存
            if (kind == "memoir" && rid.isBlank()) {
                throw ApiError("服务器说收到了，但没给记录号，稍后重试")
            }
            TextUpload(rid, o.optInt("chars"), o.optString("note"))
        }
    }

    // ── 写整本 / 写一章（后台 job，前端轮询）─────────────────────
    /**
     * 写整本要跑几段到几十段模型调用（几分钟），所以后端只能入队、不能同步等。
     * 返回 job id，调用方用 [jobs] 轮询进度。
     */
    suspend fun generateBook(chapter: String? = null, style: String = "spoken"): Result<String> {
        val body = JSONObject()
            .put("pair_id", pairId.toIntOrNull() ?: 1)
            .put("style", style)
        if (!chapter.isNullOrBlank()) body.put("chapter", chapter)
        return sendJson("/api/ai/memoir/book/generate", body).mapCatching { o ->
            val id = o.optJSONObject("job")?.str("id").orEmpty()
            if (id.isBlank()) throw ApiError("服务器没给任务号，稍后重试")
            id
        }
    }

    // ── 后台处理进度 / 录音历史 ─────────────────────────────────    /** 我昨天说的那段，处理好了没有 */
    suspend fun jobs(limit: Int = 10): Result<List<JobBrief>> =
        getJson("/api/ai/memoir/app/jobs?limit=$limit").mapCatching { o ->
            val arr = o.optJSONArray("items") ?: JSONArray()
            (0 until arr.length()).map { i ->
                val j = arr.getJSONObject(i)
                JobBrief(
                    id = j.str("id"),
                    jobType = j.str("job_type"),
                    status = j.str("status"),
                    progress = j.optInt("progress"),
                    error = j.str("error"),
                    createdAt = j.str("created_at"),
                    tokenLabel = j.optJSONObject("result")?.optString("token_label").orEmpty(),
                )
            }
        }

    /** 已上传录音的清单：记录页「录音记录」+ 7/30 天统计都用它 */
    suspend fun recordings(limit: Int = 300): Result<List<RecordingBrief>> {
        val r = getArray("/api/ai/memoir/recordings?pair_id=$pairId&limit=$limit")
        r.getOrNull()?.let { saveRawArray("recordings", it) }
        return r.mapCatching { arr -> parseRecordings(arr) }
    }

    /** 断网时也能看到录过哪些段、传没传上去 */
    fun recordingsCached(): List<RecordingBrief>? = readRawArray("recordings")?.let { arr ->
        runCatching { parseRecordings(arr) }.getOrNull()
    }

    fun recordingsCachedAt(): Long = savedAt("recordings")

    private fun parseRecordings(arr: JSONArray): List<RecordingBrief> =
        (0 until arr.length()).mapNotNull { i ->
            val o = arr.optJSONObject(i) ?: return@mapNotNull null
            val at = o.str("recorded_at")
            if (at.isBlank()) return@mapNotNull null
            RecordingBrief(
                id = o.str("id"),
                durationSec = o.optInt("duration"),
                recordedAt = at,
                status = o.str("status"),
                chars = o.optInt("transcript_chars"),
                sourceType = o.str("source_type"),
            )
        }

    // ── 主动更新记忆：上传完马上整理成事件 ──────────────────────
    /** 还有多少段「转写好了但还没整理」——决定要不要显示「现在整理」按钮 */
    data class ExtractPending(
        val transcribed: Int = 0,
        val asrPending: Int = 0,
        val minutes: Int = 0,
        val llmEnabled: Boolean = false,
        val recordingIds: List<String> = emptyList(),
    ) {
        val hasWork: Boolean get() = transcribed > 0
    }

    suspend fun extractPending(): Result<ExtractPending> =
        getJson("/api/ai/memoir/app/extract/pending").mapCatching { o ->
            val ids = o.optJSONArray("recording_ids") ?: JSONArray()
            ExtractPending(
                transcribed = o.optInt("transcribed"),
                asrPending = o.optInt("asr_pending"),
                minutes = o.optInt("minutes"),
                llmEnabled = o.optBoolean("llm_enabled", true),
                recordingIds = (0 until ids.length()).map { ids.optString(it) },
            )
        }

    /**
     * 主动整理。后端是入队（LLM 整理一段要几十秒，同步会撞上 30s 读超时），
     * 所以这里只拿回任务号，进度靠 [jobs] 轮询。
     */
    suspend fun extractNow(recordingIds: List<String>? = null): Result<Pair<Int, String>> {
        val body = JSONObject()
        if (!recordingIds.isNullOrEmpty()) {
            body.put("recording_ids", JSONArray(recordingIds))
        }
        return sendJson("/api/ai/memoir/app/extract", body).mapCatching { o ->
            val n = o.optInt("queued")
            if (n <= 0) {
                // 没得整理不是错误：转写还没完 / 都整理过了，原话直接给用户看
                throw ApiError(o.optString("note").ifBlank { "暂时没有要整理的" })
            }
            n to o.optString("note", "开始整理")
        }
    }

    // ── 人物 ────────────────────────────────────────────────────
    suspend fun people(): Result<List<Person>> {
        val r = getJson("/api/ai/memoir/people?pair_id=$pairId")
        r.getOrNull()?.let { saveRaw("people", it) }
        return r.mapCatching { o -> parsePeople(o) }
    }

    /** 断网时读上一次存下来的人物清单 */
    fun peopleCached(): List<Person>? = readRaw("people")?.let { o ->
        runCatching { parsePeople(o) }.getOrNull()
    }

    fun peopleCachedAt(): Long = savedAt("people")

    private fun parsePeople(o: JSONObject): List<Person> {
        val arr = o.optJSONArray("items") ?: JSONArray()
        return (0 until arr.length()).map { i ->
            val p = arr.getJSONObject(i)
            Person(
                id = p.str("id"),
                name = p.str("name"),
                relation = p.str("relation"),
                background = p.str("background"),
                firstSeenYear = p.intOrNull("first_seen_year"),
                eventCount = p.optInt("event_count"),
            )
        }
    }

    suspend fun personEvents(personId: String): Result<List<MemoirEvent>> {
        val r = getJson("/api/ai/memoir/people/$personId/events")
        return r.mapCatching { o ->
            // 后端正常返回 {items:[...]}；若只返回单个对象也兜住
            val arr = o.optJSONArray("items") ?: JSONArray().put(o)
            parseEventArray(arr)
        }
    }

    // ── 图谱 ────────────────────────────────────────────────────
    suspend fun graph(minWeight: Int = 1, ego: Boolean = true): Result<MemoirGraph> {
        val e = if (ego) "&ego=true" else ""
        val r = getJson(
            "/api/ai/memoir/graph?pair_id=$pairId&min_weight=$minWeight" +
                "&include_pending=true$e"
        )
        r.getOrNull()?.let { saveRaw("graph", it) }
        return r.mapCatching { o -> parseGraph(o) }
    }

    /** 断网时画本机存的那一张图；没存过返回 null */
    fun graphCached(): MemoirGraph? = readRaw("graph")?.let { o ->
        runCatching { parseGraph(o) }.getOrNull()
    }

    fun graphCachedAt(): Long = savedAt("graph")

    /**
     * 手机上能画出来的图 —— 「服务端存的那张」没有时，用本机事件自己算一张。
     *
     * 这条路径的意义：图谱页原来只有 `/graph` 一个来源，那个接口一次没成功过，
     * 手机里就永远是空的，一进去只能看到「服务器出错了」。
     * 但事件本身（人名、年份、人生阶段）已经存在手机里了，图完全能自己算。
     */
    fun localGraph(): MemoirGraph? {
        val events = localEvents() ?: return null
        if (events.isEmpty()) return null
        return LocalGraph.build(events)
    }

    /** 断网时的人物清单：本机人物表优先，没有就用事件里出现过的人 */
    fun localPeople(): List<Person>? =
        peopleCached()?.takeIf { it.isNotEmpty() }
            ?: localEvents()?.let { LocalGraph.people(it) }?.takeIf { it.isNotEmpty() }

    /** 本机存的事件：全量那份优先，没有就用「最近讲的」那份（图谱/人物都用它） */
    fun localEvents(): List<MemoirEvent>? {
        val all = timelineCached()
        val recent = timelineRecentCached()
        return when {
            !all.isNullOrEmpty() -> all
            !recent.isNullOrEmpty() -> recent
            else -> null
        }
    }

    private fun parseGraph(o: JSONObject): MemoirGraph {
        val nodesArr = o.optJSONArray("nodes") ?: JSONArray()
        val edgesArr = o.optJSONArray("edges") ?: JSONArray()
        val s = o.optJSONObject("stats") ?: JSONObject()
        return MemoirGraph(
            nodes = (0 until nodesArr.length()).map { i ->
                val n = nodesArr.getJSONObject(i)
                val ch = n.optJSONArray("chapters")
                GraphNode(
                    id = n.str("id"),
                    name = n.str("name"),
                    relation = n.str("relation"),
                    firstSeenYear = n.intOrNull("first_seen_year"),
                    eventCount = n.optInt("event_count"),
                    ego = n.optBoolean("ego", false),
                    chapters = if (ch == null) emptyList() else
                        (0 until ch.length()).map { ch.optString(it) },
                )
            },
            edges = (0 until edgesArr.length()).map { i ->
                val e2 = edgesArr.getJSONObject(i)
                GraphEdge(e2.str("source"), e2.str("target"), e2.optInt("weight", 1))
            },
            events = s.optInt("events"),
            yearMin = s.intOrNull("year_min"),
            yearMax = s.intOrNull("year_max"),
        )
    }

    // ── 图谱历史版本 ────────────────────────────────────────────
    suspend fun graphSnapshots(): Result<List<GraphSnapshot>> {
        val r = getJson("/api/ai/memoir/graph/snapshots?pair_id=$pairId")
        r.getOrNull()?.let { saveRaw("snapshots", it) }
        return r.mapCatching { o -> parseSnapshotList(o) }
    }

    /** 断网时版本清单也能点开（清单在手机上，能打开哪几版取决于存过哪些） */
    fun graphSnapshotsCached(): List<GraphSnapshot>? = readRaw("snapshots")?.let { o ->
        runCatching { parseSnapshotList(o) }.getOrNull()
    }

    private fun parseSnapshotList(o: JSONObject): List<GraphSnapshot> {
        val arr = o.optJSONArray("items") ?: JSONArray()
        return (0 until arr.length()).map { i ->
            val x = arr.getJSONObject(i)
            GraphSnapshot(
                id = x.str("id"),
                version = x.optInt("version"),
                docId = x.str("doc_id").ifBlank { null },
                nodeCount = x.optInt("node_count"),
                edgeCount = x.optInt("edge_count"),
                eventCount = x.optInt("event_count"),
                note = x.str("note"),
                createdAt = x.str("created_at").ifBlank { null },
            )
        }
    }

    suspend fun graphSnapshot(id: String): Result<GraphSnapshot> {
        val r = getJson("/api/ai/memoir/graph/snapshots/$id")
        r.getOrNull()?.let { saveRaw("snap_${safeKey(id)}", it) }
        return r.mapCatching { parseGraphSnapshot(it) }
    }

    /** 打开过的某一版定格，整张图都留在手机上 */
    fun graphSnapshotCached(id: String): GraphSnapshot? =
        readRaw("snap_${safeKey(id)}")?.let { o ->
            runCatching { parseGraphSnapshot(o) }.getOrNull()
        }

    suspend fun saveGraphSnapshot(note: String = "手机留存"): Result<GraphSnapshot> {
        return sendJson(
            "/api/ai/memoir/graph/snapshot?pair_id=$pairId",
            JSONObject().put("note", note),
        ).mapCatching { parseGraphSnapshot(it) }
    }

    private fun parseGraphSnapshot(o: JSONObject): GraphSnapshot {
        val s = o.optJSONObject("graph") ?: JSONObject()
        val nodesArr = s.optJSONArray("nodes") ?: JSONArray()
        val edgesArr = s.optJSONArray("edges") ?: JSONArray()
        val stat = s.optJSONObject("stats") ?: JSONObject()
        val g = MemoirGraph(
            nodes = (0 until nodesArr.length()).map { i ->
                val n = nodesArr.getJSONObject(i)
                val ch = n.optJSONArray("chapters")
                GraphNode(
                    id = n.str("id"),
                    name = n.str("name"),
                    relation = n.str("relation"),
                    firstSeenYear = n.intOrNull("first_seen_year"),
                    eventCount = n.optInt("event_count"),
                    ego = n.optBoolean("ego", false),
                    chapters = if (ch == null) emptyList() else
                        (0 until ch.length()).map { ch.optString(it) },
                )
            },
            edges = (0 until edgesArr.length()).map { i ->
                val e = edgesArr.getJSONObject(i)
                GraphEdge(e.str("source"), e.str("target"), e.optInt("weight", 1))
            },
            events = stat.optInt("events"),
            yearMin = stat.intOrNull("year_min"),
            yearMax = stat.intOrNull("year_max"),
        )
        return GraphSnapshot(
            id = o.str("id"),
            version = o.optInt("version"),
            docId = o.str("doc_id").ifBlank { null },
            nodeCount = nodesArr.length(),
            edgeCount = edgesArr.length(),
            eventCount = stat.optInt("events"),
            note = o.str("note"),
            createdAt = o.str("created_at").ifBlank { null },
            graph = g,
            rawJson = s.toString(),
        )
    }

    // ── 文学回忆录 ──────────────────────────────────────────────
    /** 书稿列表。🔴 2026-11-27：正文是最终产物，必须像时间线一样留一份在本机，
     *  隧道一抖不能让「回忆」tab 变空白。 */
    /** 回忆录页顶部状态：录音 / 转写 / 事件提取 / 成文 四个时间点 + 差值 */
    suspend fun docStatus(): Result<DocStatus> {
        val r = getJson("/api/ai/memoir/app/doc/status")
        r.getOrNull()?.let { saveRaw("doc_status", it) }
        return r.mapCatching { o -> parseDocStatus(o) }
    }

    /** 断网时读上一次存下的状态；没存过返回 null */
    fun docStatusCached(): DocStatus? = readRaw("doc_status")?.let { o ->
        runCatching { parseDocStatus(o) }.getOrNull()
    }

    /**
     * 🔴 2026-11-28：这里原来用 optString。JSON 里字段是**显式 null** 时，
     * org.json 的 optString 会把 null 变成字符串 "null"（不是空串），
     * 于是「还没有录音」会显示成「最后一次录音：null」。必须走 str() 才判得出空。
     */
    private fun parseDocStatus(o: JSONObject): DocStatus = DocStatus(
        lastRecordingAt = o.str("last_recording_at").ifBlank { null },
        asrPending = o.optInt("asr_pending"),
        lastExtractAt = o.str("last_extract_at").ifBlank { null },
        lastDocAt = o.str("last_doc_at").ifBlank { null },
        lastDocTitle = o.str("last_doc_title"),
        lastDocVersion = o.optInt("last_doc_version"),
        lastDocWordCount = o.optInt("last_doc_word_count"),
        charsSinceDoc = o.optInt("chars_since_doc"),
        recordingsSinceDoc = o.optInt("recordings_since_doc"),
        eventsSinceDoc = o.optInt("events_since_doc"),
        eventCharsSinceDoc = o.optInt("event_chars_since_doc"),
    )

    suspend fun docs(scope: String = "all"): Result<List<MemoirDoc>> {
        val r = getJson("/api/ai/memoir/docs?pair_id=$pairId&scope=$scope")
        r.getOrNull()?.let { saveRaw("docs_$scope", it) }
        return r.mapCatching { o -> parseDocs(o.optJSONArray("items") ?: JSONArray()) }
    }

    /** 断网时读上一次存下的书稿目录；没存过返回 null */
    fun docsCached(scope: String = "all"): List<MemoirDoc>? =
        readRaw("docs_$scope")?.let { o ->
            runCatching { parseDocs(o.optJSONArray("items") ?: JSONArray()) }.getOrNull()
        }

    fun docsCachedAt(scope: String = "all"): Long = savedAt("docs_$scope")

    private fun parseDocs(arr: JSONArray): List<MemoirDoc> =
        (0 until arr.length()).map { i ->
            val d = arr.getJSONObject(i)
            MemoirDoc(
                id = d.str("id"),
                title = d.str("title").ifBlank { "（无标题）" },
                version = d.optInt("version", 1),
                wordCount = d.optInt("word_count"),
                createdAt = d.str("created_at").ifBlank { null },
            )
        }

    /** 单篇正文：展开过就留本机，断网也能读（产物的最后一公里） */
    suspend fun docDetail(docId: String): Result<MemoirDoc> {
        val r = getJson("/api/ai/memoir/docs/$docId")
        r.getOrNull()?.let { saveRaw("doc_${safeKey(docId)}", it) }
        return r.mapCatching { d -> parseDocDetail(d) }
    }

    fun docDetailCached(docId: String): MemoirDoc? =
        readRaw("doc_${safeKey(docId)}")?.let { o ->
            runCatching { parseDocDetail(o) }.getOrNull()
        }

    private fun parseDocDetail(d: JSONObject) = MemoirDoc(
        id = d.str("id"),
        title = d.str("title").ifBlank { "（无标题）" },
        version = d.optInt("version", 1),
        wordCount = d.optInt("word_count"),
        createdAt = d.str("created_at").ifBlank { null },
        content = d.str("content"),
        outline = parseDocOutline(d),
    )

    /** 段落大纲：后端每版都给；老接口没给就留空，页面自己从正文提取 */
    private fun parseDocOutline(d: JSONObject): List<DocOutlineItem> {
        val arr = d.optJSONArray("outline") ?: return emptyList()
        val out = ArrayList<DocOutlineItem>()
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            val title = o.str("title")
            if (title.isNotBlank()) {
                out.add(DocOutlineItem(
                    index = o.optInt("index", out.size + 1),
                    title = title,
                    offset = o.optInt("offset", 0),
                    chars = o.optInt("chars", 0),
                    level = o.optInt("level", 2),
                ))
            }
        }
        return out
    }

    // ── 书稿网页：阅读窗只认这一份（2026-12-06）──────────────────
    /**
     * 整页 HTML 原样拿回来。正文、目录、锚点、字号、深色全在这份里，
     * App 不再自己排版 —— 双端（安卓/鸿蒙）和浏览器看到的完全一致。
     * 拿到就存成本机文件，下次断网直接读它。
     */
    suspend fun docHtml(docId: String): Result<String> = withContext(Dispatchers.IO) {
        val url = (base + "/api/ai/memoir/docs/$docId/html").toHttpUrlOrNull()
            ?: return@withContext Result.failure(ApiError("服务器地址格式不对：$base"))
        val req = Request.Builder().url(url).get().apply {
            if (token.isNotBlank()) header("X-Memoir-Token", token)
        }.build()
        try {
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    return@withContext Result.failure(
                        ApiError(friendlyHttp(resp.code, text), resp.code))
                }
                if (text.isBlank()) {
                    return@withContext Result.failure(ApiError("这一版还是空的"))
                }
                saveHtml(docId, text)
                Result.success(text)
            }
        } catch (e: IOException) {
            Result.failure(ApiError(friendlyNet(e)))
        } catch (e: Exception) {
            Result.failure(ApiError("这一章读不下来：${e.message}"))
        }
    }

    fun docHtmlFile(docId: String): File =
        File(File(ctx.filesDir, "books").apply { mkdirs() }, "${safeKey(docId)}.html")

    /** 本机存过的那一份；没有就返回 null（页面自己去联网） */
    fun docHtmlCached(docId: String): File? =
        docHtmlFile(docId).let { if (it.exists() && it.length() > 0) it else null }

    /** 先写 .tmp 再改名：万一写到一半断了，不会留下半页 HTML 顶掉旧的 */
    private fun saveHtml(docId: String, html: String) {
        runCatching {
            val f = docHtmlFile(docId)
            val tmp = File(f.parentFile, f.name + ".tmp")
            tmp.writeText(html, Charsets.UTF_8)
            if (f.exists()) f.delete()
            tmp.renameTo(f)
        }
    }

    // ── 统计 ────────────────────────────────────────────────────
    suspend fun stats(): Result<Usage> {
        val r = getJson("/api/ai/memoir/stats?pair_id=$pairId")
        r.getOrNull()?.let { saveRaw("stats", it) }
        return r.mapCatching { o ->
            Usage(
                recordings = o.optInt("recordings"),
                events = o.optInt("events"),
                people = o.optInt("people"),
            )
        }
    }

    /** 断网时顶部那行统计也有数，不至于显示「加载失败」 */
    fun statsCached(): Usage? = readRaw("stats")?.let { o ->
        runCatching {
            Usage(o.optInt("recordings"), o.optInt("events"), o.optInt("people"))
        }.getOrNull()
    }

    // ── 数据同步中心 ────────────────────────────────────────────
    /** 读电脑端摘要（只读，不写、不触发生成/整理）。摘要也留一份到本机。 */
    suspend fun syncSummary(): Result<SyncSummary> {
        val r = getJson("/api/ai/memoir/app/sync/summary")
        r.getOrNull()?.let { saveRaw("sync_summary", it) }
        return r.mapCatching { o ->
            val ev = o.optJSONObject("events") ?: JSONObject()
            val dc = o.optJSONObject("docs") ?: JSONObject()
            val gr = o.optJSONObject("graph") ?: JSONObject()
            val arr = dc.optJSONArray("items") ?: JSONArray()
            SyncSummary(
                eventsTotal = ev.optInt("total"),
                eventsConfirmed = ev.optInt("confirmed"),
                eventsPending = ev.optInt("pending"),
                latestRecordedAt = ev.str("latest_recorded_at").ifBlank { null },
                docsTotal = dc.optInt("total"),
                docs = (0 until arr.length()).map { i ->
                    val d = arr.getJSONObject(i)
                    SyncDocBrief(
                        id = d.str("id"), title = d.str("title"),
                        version = d.optInt("version", 1), wordCount = d.optInt("word_count"),
                        createdAt = d.str("created_at").ifBlank { null },
                        docType = d.str("doc_type"),
                    )
                },
                graphPeople = gr.optInt("people"), graphEdges = gr.optInt("edges"),
                graphEvents = gr.optInt("events"),
                people = o.optInt("people"), recordings = o.optInt("recordings"),
                serverTime = o.str("server_time").ifBlank { null },
            )
        }
    }

    /** 上次成功拉到的电脑摘要（断网时同步中心还能显示"上次看到的电脑端"） */
    fun syncSummaryCached(): SyncSummary? = readRaw("sync_summary")?.let { raw ->
        runCatching {
            val o = raw
            val ev = o.optJSONObject("events") ?: JSONObject()
            val dc = o.optJSONObject("docs") ?: JSONObject()
            val gr = o.optJSONObject("graph") ?: JSONObject()
            val arr = dc.optJSONArray("items") ?: JSONArray()
            SyncSummary(
                ev.optInt("total"), ev.optInt("confirmed"), ev.optInt("pending"),
                ev.str("latest_recorded_at").ifBlank { null },
                dc.optInt("total"),
                (0 until arr.length()).map { i ->
                    val d = arr.getJSONObject(i)
                    SyncDocBrief(d.str("id"), d.str("title"), d.optInt("version", 1),
                        d.optInt("word_count"), d.str("created_at").ifBlank { null },
                        d.str("doc_type"))
                },
                gr.optInt("people"), gr.optInt("edges"), gr.optInt("events"),
                o.optInt("people"), o.optInt("recordings"), o.str("server_time").ifBlank { null },
            )
        }.getOrNull()
    }

    fun syncSummaryCachedAt(): Long = savedAt("sync_summary")

    /**
     * 🔴 一键同步（下行：电脑 → 手机）。只拉只读产物，绝不做任何写操作。
     * 回来后手机各页面都从缓存读，所以只要缓存更新，界面就跟着新。
     *
     * 2026-11-27 用户要求「手机和电脑数据文件同步」：
     *   文本成品一律拉全——书稿**正文**（以前只拉目录，点开才下载）也在这里一次性补齐；
     *   音频大文件不同步（项目口径：音频只是上传→转写媒介，两端 7 天/30 条清理）。
     *
     * 返回成功项数，9 项全成功算 9。
     */
    suspend fun syncAllFromServer(): Pair<Int, List<String>> {
        var ok = 0
        val failed = ArrayList<String>()
        suspend fun step(name: String, call: suspend () -> Boolean) {
            if (call()) ok++ else failed.add(name)
        }
        step("事件") { timeline(includePending = true, limit = 300, sort = "recent").isSuccess }
        step("录音") { recordings().isSuccess }
        step("人物") { people().isSuccess }
        step("图谱") { graph().isSuccess }
        step("统计") { stats().isSuccess }
        step("盘点") { coverage(refresh = false).isSuccess }

        // 书稿目录 → 逐篇拉正文落缓存（几十 KB/篇，离线可整本读）
        val docsOk = docs("all").isSuccess
        if (docsOk) {
            ok++
            val briefs = docsCached("all").orEmpty()
            var bodyOk = true
            for (d in briefs.take(40)) {          // 上限防止历史版本过多拖慢同步
                if (!docDetail(d.id).isSuccess) bodyOk = false
            }
            if (bodyOk) ok++ else failed.add("书稿正文")
        } else {
            failed.add("书稿")
        }
        return ok to failed
    }

    // ── 解析 ────────────────────────────────────────────────────
    private fun parseEventArray(arr: JSONArray): List<MemoirEvent> =
        (0 until arr.length()).map { parseEvent(arr.getJSONObject(it), detail = false) }

    private fun parseEvent(o: JSONObject, detail: Boolean): MemoirEvent {
        val people = o.optJSONArray("people")?.let { arr ->
            (0 until arr.length()).mapNotNull { i ->
                val item = arr.opt(i)
                when (item) {
                    is JSONObject -> item.str("name").ifBlank { null }
                    is String -> item.ifBlank { null }
                    else -> null
                }
            }
        } ?: emptyList()
        val peopleDetail = o.optJSONArray("people_detail")?.let { arr ->
            (0 until arr.length()).mapNotNull { i ->
                arr.optJSONObject(i)?.str("name")?.ifBlank { null }
            }
        } ?: emptyList()

        val siblings = if (detail) o.optJSONArray("story_siblings")?.let { arr ->
            (0 until arr.length()).mapNotNull { i ->
                arr.optJSONObject(i)?.let { s ->
                    StorySibling(
                        id = s.str("id"),
                        summary = s.str("summary"),
                        timeLabel = s.str("time_label"),
                    )
                }
            }
        } ?: emptyList() else emptyList()

        return MemoirEvent(
            id = o.str("id"),
            timeLabel = o.str("time_label"),
            // 方案 B 起后端有专门的展示字段（结构拼出来的，不读后缀）；老后端退回 time_label
            timeDisplay = o.str("time_display").ifBlank { o.str("time_label") },
            kind = o.optString("kind", "episode").ifBlank { "episode" },
            yearStart = o.intOrNull("year_start"),
            summary = o.str("summary"),
            content = if (detail) o.str("content") else "",
            originalQuote = if (detail) o.str("original_quote") else "",
            people = (people + peopleDetail).distinct(),
            place = o.str("place"),
            status = o.optString("status", "confirmed").ifBlank { "confirmed" },
            emotion = o.str("emotion"),
            chapter = o.str("chapter"),
            topic = o.str("topic"),
            storyId = o.str("story_id"),
            storyTitle = o.str("story_title"),
            storySiblings = siblings,
            // 录入时间优先用后端返回的录音时间；老后端兜底用 created_at（但不撒谎：字段名仍分开）
            recordedAt = o.str("recorded_at").ifBlank { null },
            createdAt = o.str("created_at").ifBlank { null },
            updatedAt = o.str("updated_at").ifBlank { null },
        )
    }

    // ── 错误文案 ────────────────────────────────────────────────

    /** 网络层异常翻译：不要给老人看 java.net.ConnectException */
    private fun friendlyNet(e: IOException): String = when (e) {
        is java.net.SocketTimeoutException -> "服务器没应答，可能是网络慢或服务没开"
        is java.net.UnknownHostException -> "找不到服务器，检查设置里的地址"
        is java.net.ConnectException -> "连不上服务器，检查网络或设置里的地址"
        else -> "网络不通：${e.message ?: e.javaClass.simpleName}"
    }

    private fun friendlyHttp(code: Int, body: String): String {
        val detail = runCatching { JSONObject(body).optString("detail") }.getOrNull().orEmpty()
        // 技术细节只进日志，不给长辈看（2026-12-14 A8）
        AppLog.w("Api", "HTTP $code | ${body.take(300)}")
        // 401：凭证失效/被停用 → 通知重新登录，本地数据保留（A7）
        if (code == 401) com.yishu.memoir.util.AuthGuard.onUnauthorized(ctx)
        return when (code) {
            // 401 直接把后端原话显示出来（「凭证无效或已停用，请重新登录」等）
            401 -> if (detail.isNotBlank()) detail else "登录已过期，请重新登录"
            403 -> if (detail.isNotBlank()) detail else "这一步暂时没有权限，请联系管理员"
            // 404 只说人话，不叫用户「重启服务」（A8）
            404 -> "这一步暂时没办好，请稍后再试；还不行就告诉管理员"
            422 -> if (detail.isNotBlank()) detail else "填写的内容不对，请检查后再试"
            in 500..599 -> "电脑那边暂时没响应，请稍后再试"
            else -> "请求没成功（$code）" + if (detail.isNotBlank()) "：$detail" else ""
        }
    }

    // ── A11 日志回传 / A14 版本检查 ─────────────────────────────
    suspend fun uploadLog(text: String): Result<Unit> {
        val body = JSONObject().put("text", text.take(200_000)).put("kind", "log")
        return sendJson("/api/ai/memoir/app/log", body).map { }
    }

    suspend fun appVersion(): Result<AppVersionInfo> = withContext(Dispatchers.IO) {
        val url = (base + "/api/ai/memoir/app/version").toHttpUrlOrNull()
            ?: return@withContext Result.failure(ApiError("服务器地址格式不对：$base"))
        val req = Request.Builder().url(url).get().apply {
            if (token.isNotBlank()) header("X-Memoir-Token", token)
        }.build()
        try {
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    return@withContext Result.failure(
                        ApiError(friendlyHttp(resp.code, text), resp.code))
                }
                val o = JSONObject(text)
                Result.success(AppVersionInfo(
                    versionName = o.optString("versionName", ""),
                    versionCode = o.optInt("versionCode", 0),
                    notes = o.optString("notes", ""),
                ))
            }
        } catch (e: IOException) {
            Result.failure(ApiError(friendlyNet(e)))
        } catch (e: Exception) {
            Result.failure(ApiError("版本信息解析失败：${e.message}"))
        }
    }
}

data class AppVersionInfo(val versionName: String, val versionCode: Int, val notes: String)

class ApiError(message: String, val code: Int = 0) : Exception(message) {
    /**
     * 值不值得等会儿再试。
     * code=0 表示请求根本没发出去（超时/断网/DNS），这种一定要排进队列重试；
     * 4xx（除 408/429）是请求本身不对，重试一百次也一样，直接判死让人看见。
     */
    val retryable: Boolean
        get() = code == 0 || code == 408 || code == 429 || code >= 500
}

/** 登录/注册成功后后端返回的会话。 */
data class LoginSession(
    val username: String,
    val displayName: String,
    val token: String,
    val pairId: Int,
    val usedBase: String = "",
)

// org.json 便利扩展：null 安全
private fun JSONObject.str(key: String): String =
    if (isNull(key)) "" else optString(key, "")

private fun JSONObject.intOrNull(key: String): Int? =
    if (isNull(key)) null else optInt(key)

/** job 对象 → JobBrief（outline/generate 回执用） */
private fun parseJob(j: JSONObject): JobBrief = JobBrief(
    id = j.str("id"), jobType = j.str("job_type"), status = j.str("status"),
    progress = j.optInt("progress"), error = j.str("error"), createdAt = j.str("created_at"),
)

/** 后端大纲 JSON → APP 模型 */
private fun parseOutline(o: JSONObject): Outline {
    val chapters = o.optJSONArray("chapters")?.let { arr ->
        (0 until arr.length()).mapNotNull { i ->
            arr.optJSONObject(i)?.let { ch ->
                val pieces = ch.optJSONArray("pieces")?.let { pa ->
                    (0 until pa.length()).mapNotNull { j ->
                        pa.optJSONObject(j)?.let { p ->
                            val ids = p.optJSONArray("event_ids")?.let { ea ->
                                (0 until ea.length()).map { ea.optString(it) }
                            }.orEmpty().toMutableList()
                            OutlinePiece(
                                p.str("id"), p.str("title"), ids,
                                p.optInt("word_count"), p.str("note"),
                                topic = p.str("topic"),
                            )
                        }
                    }
                }.orEmpty().toMutableList()
                OutlineChapter(ch.str("id"), ch.str("title"), ch.str("group_key"), pieces)
            }
        }
    }.orEmpty().toMutableList()
    val stats = o.optJSONObject("stats") ?: JSONObject()
    return Outline(
        title = o.str("title").ifBlank { "我的回忆录" },
        chapters = chapters,
        chapterCount = stats.optInt("chapter_count"),
        pieceCount = stats.optInt("piece_count"),
        eventCount = stats.optInt("event_count"),
        hint = o.str("hint"),
        order = o.str("order").ifBlank { stats.str("order") }.ifBlank { "topic" },
    )
}

/** 已保存的某版结构 → OutlineVersion */
private fun parseOutlineVersion(o: JSONObject): OutlineVersion {
    val outline = o.optJSONObject("outline")?.let { parseOutline(it) }
    return OutlineVersion(
        id = o.str("id"), version = o.optInt("version"),
        title = o.str("title"), status = o.str("status"),
        outline = outline, note = o.str("note"),
        createdAt = o.optString("created_at", "").ifBlank { null },
    )
}

/** APP 模型 → 后端大纲 JSON（保存/生成时用） */
private fun outlineToJson(o: Outline): JSONObject {
    val chapters = org.json.JSONArray()
    o.chapters.forEach { ch ->
        val pieces = org.json.JSONArray()
        ch.pieces.forEach { p ->
            val ids = org.json.JSONArray()
            p.eventIds.forEach { ids.put(it) }
            pieces.put(
                JSONObject()
                    .put("id", p.id).put("title", p.title)
                    .put("event_ids", ids).put("word_count", p.wordCount)
                    .put("note", p.note).put("topic", p.topic),
            )
        }
        chapters.put(
            JSONObject()
                .put("id", ch.id).put("title", ch.title)
                .put("group_key", ch.groupKey).put("pieces", pieces),
        )
    }
    return JSONObject().put("title", o.title).put("order", o.order).put("chapters", chapters)
}
