package com.yishu.memoir.record

import android.Manifest
import com.yishu.memoir.util.FontScale
import android.animation.ValueAnimator
import android.app.AlertDialog
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.media.MediaPlayer
import android.graphics.Color
import android.text.SpannableString
import android.text.Spanned
import android.text.style.ForegroundColorSpan
import android.text.style.StyleSpan
import android.util.Base64
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.Gravity
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.view.animation.AccelerateDecelerateInterpolator
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.fragment.app.Fragment
import androidx.lifecycle.lifecycleScope
import com.yishu.memoir.App
import androidx.recyclerview.widget.LinearLayoutManager
import androidx.recyclerview.widget.RecyclerView
import com.yishu.memoir.Config
import com.yishu.memoir.R
import com.yishu.memoir.databinding.FragmentRecordBinding
import com.yishu.memoir.databinding.ItemDraftBinding
import com.yishu.memoir.databinding.ItemEventRowBinding
import com.yishu.memoir.databinding.ItemRecordingRowBinding
import com.yishu.memoir.net.Api
import com.yishu.memoir.net.InterviewSession
import com.yishu.memoir.net.InterviewTts
import com.yishu.memoir.net.TtsSegment
import com.yishu.memoir.net.MemoirEvent
import com.yishu.memoir.net.RecordingBrief
import com.yishu.memoir.net.sortedByRecentlyTold
import com.yishu.memoir.settings.SettingsActivity
import com.yishu.memoir.util.AppLog
import com.yishu.memoir.util.LocalCache
import com.yishu.memoir.util.LocalSaver
import com.yishu.memoir.util.Notify
import com.yishu.memoir.util.PageSettings
import com.yishu.memoir.util.SectionFold
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.io.RandomAccessFile
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale

class RecordFragment : Fragment(R.layout.fragment_record) {

    // 🔴 2026-11-30：原来还有个 BUSY，只用来「上传/存文字时锁住录音按钮」。
    // 录音和上传本来就该并行，这个状态已删除。
    private enum class State { IDLE, RECORDING }

    private var _b: FragmentRecordBinding? = null
    private val b get() = _b!!

    private val recorder = WavRecorder()
    /** 边录边传：按停顿把已说完的段编码成 AAC 逐个送出（2026-12-06） */
    private var spool: SegmentSpool? = null
    private var state = State.IDLE
    private var currentWav: File? = null
    private var recordedAt: String = ""
    private var tickJob: Job? = null
    private var pulse: ValueAnimator? = null
    private var titleTaps = 0
    private var lastTapAt = 0L

    // ── 30fps 波形刷新 + 本地回放 + 上传状态列表 ──
    private val uiHandler = Handler(Looper.getMainLooper())
    private var waveformRunning = false
    private var currentPlayer: MediaPlayer? = null
    private lateinit var draftAdapter: DraftAdapter

    // ── 采访引导（2026-12-17）───────────────────────────────────
    private var interview: InterviewSession? = null
    private var interviewLoading = false
    private var recordingKind = "manual"      // interview / manual
    private var pendingKind = "manual"        // 本次点击后要启动的类型（权限回调用）
    private var paused = false
    private var pauseStartedAt = 0L
    private var pausedTotalMs = 0L
    private var muted = false
    private var guidancePurpose: String = "" // start / next / confirm
    private var guidanceWaiting = false      // 静音/失败时等用户点“开始说”
    private var ttsPlayer: MediaPlayer? = null
    private var ttsFile: File? = null
    private var highlightHandler = Handler(Looper.getMainLooper())
    private var highlightRunnable: Runnable? = null
    private var highlightStartedAt = 0L
    private var highlightSegments: List<TtsSegment> = emptyList()
    private var reporterPlainText: String = ""
    private var liveReplyText: String = ""
    private var captionJob: Job? = null
    private var captionCursor = 0L
    @Volatile private var captionInFlight = false
    private val prefs: SharedPreferences by lazy {
        requireContext().applicationContext.getSharedPreferences("memoir_ui", 0)
    }

    /** 统计：7 天 / 30 天 + 一次拉回来的全部录音（切 tab 不重复请求） */
    private var statRange = 7
    private var allRecordings: List<RecordingBrief> = emptyList()
    private var pipelineJob: Job? = null
    private var extractJob: Job? = null
    private var autoRefreshJob: Job? = null

    /**
     * 当前这一轮后台上传。
     * 🔴 它和录音完全解耦：上传在跑时用户随时可以再按录音，两件事互不等待。
     */
    private var uploadJob: Job? = null

    /** 上传途中又有新录音进来：跑完这一轮再补一轮，别让它干等到下次进页面 */
    @Volatile private var uploadAgain = false

    /** 三组列表的折叠开关（默认 3 行，偏好存本机，反复安装不重置） */
    private var foldDrafts: SectionFold? = null
    private var foldRecent: SectionFold? = null
    private var foldRec: SectionFold? = null
    private var allRecentEvents: List<MemoirEvent> = emptyList()
    private var allRecList: List<RecordingBrief> = emptyList()
    private var allDrafts: List<UploadQueue.DraftView> = emptyList()

    /** 波形由录音线程写数组、UI 线程读数组；只用 invalidate 驱动，不在录音线程碰 View */
    private val waveformTick = object : Runnable {
        override fun run() {
            if (!waveformRunning) return
            if (_b == null) { waveformRunning = false; return }
            b.waveform.invalidate()
            uiHandler.postDelayed(this, 33)   // ~30fps
        }
    }

    private val permLauncher =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            if (!granted) {
                toast(getString(R.string.record_permission_denied))
                return@registerForActivityResult
            }
            if (pendingKind == "interview") playCurrentGuidance()
            else beginRecording()
        }

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        super.onViewCreated(view, savedInstanceState)
        FontScale.relax(view)
        _b = FragmentRecordBinding.bind(view)

        b.btnRecord.setOnClickListener { onMainButton() }
        muted = prefs.getBoolean("interview_muted", false)
        b.btnMute.setOnClickListener { toggleMute() }
        b.btnManual.setOnClickListener { onManualButton() }
        b.btnReplay.setOnClickListener { replayCurrentGuidance() }
        b.btnInterrupt.setOnClickListener { interruptGuidance() }
        b.btnStartWhenMuted.setOnClickListener { if (guidanceWaiting) continueAfterGuidance() }
        b.btnTopicDone.setOnClickListener { onTopicDone() }
        b.btnTopicKeep.setOnClickListener { onTopicKeep() }
        b.btnFinishToday.setOnClickListener { onFinishToday() }
        renderMute()
        b.cardPending.setOnClickListener { retryPending() }
        b.tvTitle.setOnClickListener { onTitleTap() }
        // 「查看全部 ›」= 跳到记忆页看完整时间线（2026-12-15：不再单开旧页面）
        b.tvViewAll.setOnClickListener {
            (activity as? com.yishu.memoir.MainActivity)?.showTab("graph")
        }
        // 说不出口、只想补一句的时候用打字，走 POST /app/upload/text
        b.btnTypeText.setOnClickListener { openTextComposer() }
        // 7 天 / 30 天统计切换
        b.tabRec7.setOnClickListener { selectStatRange(7) }
        b.tabRec30.setOnClickListener { selectStatRange(30) }
        // 设置入口：点头像，或沿用「连点标题 7 次」手势（老人不用记手势也能进）
        val openSettings = {
            startActivity(Intent(requireContext(), SettingsActivity::class.java))
        }
        b.btnSettings.setOnClickListener { openSettings() }
        b.tvAvatar.setOnClickListener { openSettings() }

        // 本地录音列表：待传/上传中/已传/失败 一眼可见
        b.draftRecycler.layoutManager = LinearLayoutManager(requireContext())
        draftAdapter = DraftAdapter()
        b.draftRecycler.adapter = draftAdapter
        b.btnUploadAll.setOnClickListener { uploadAllPending() }

        // 三组折叠：默认 3 行，点组内「展开全部」看全部；状态写本机
        foldDrafts = SectionFold(requireContext(), "drafts", b.btnFoldDrafts, { refreshDrafts() })
        foldRecent = SectionFold(requireContext(), "recent_v2", b.btnFoldRecent, {
            renderRecentEvents(allRecentEvents, 0L)
        })
        foldRec = SectionFold(requireContext(), "recordings", b.btnFoldRec, { renderRecordings(allRecList, 0L) })

        // 主动更新记忆：不必等后台轮到，点一下立刻整理
        b.btnExtract.setOnClickListener { doUpdateMemory() }

        // 手动跟电脑对一次成品（自动同步在 onResume / 任务结束时都会跑）
        b.tvSyncPc.setOnClickListener {
            if (!Config.isConfigured(requireContext())) {
                toast("还没设置上传凭证，去设置里填一下")
                return@setOnClickListener
            }
            b.tvSyncPc.isEnabled = false
            b.tvSyncPc.text = "正在对…"
            viewLifecycleOwner.lifecycleScope.launch {
                syncFromPc(quiet = false)
                if (_b != null) {
                    b.tvSyncPc.text = "↻ 跟电脑对一次"
                    b.tvSyncPc.isEnabled = true
                }
            }
        }

        recorder.listener = object : WavRecorder.Listener {
            override fun onAmplitude(level: Float) {
                uiHandler.post {
                    if (_b == null || state != State.RECORDING) return@post
                    val scale = 1f + level * 0.18f
                    b.pulseRing.scaleX = scale
                    b.pulseRing.scaleY = scale
                    b.pulseRing.alpha = 0.35f + level * 0.5f
                }
            }

            /** 原始 PCM 采样直接推给示波器（录音线程调用，push 内部只改数组） */
            override fun onWaveform(samples: ShortArray, count: Int) {
                if (_b != null && waveformRunning) b.waveform.push(samples, count)
            }

            /** 说话 / 静音状态：解决「按了录音但看不出有没有在采音」 */
            override fun onVadState(speaking: Boolean, rms: Int, silenceMs: Long) {
                uiHandler.post {
                    if (_b == null || state != State.RECORDING) return@post
                    b.tvVad.visibility = View.VISIBLE
                    if (speaking) {
                        b.tvVad.text = "正在听您说…"
                        b.tvVad.setTextColor(ContextCompat.getColor(requireContext(), R.color.warm_accent))
                    } else {
                        val sec = silenceMs / 1000
                        // 静音满 60 秒开始醒目倒数：明确告诉老人「再不说就自动收了」
                        if (sec >= WavRecorder.SILENCE_WARN_SEC) {
                            val left = (WavRecorder.SILENCE_AUTO_STOP_MS - silenceMs) / 1000 + 1
                            b.tvVad.text = "还在录 · 静音 ${sec} 秒，${left} 秒后自动收尾——请接着说"
                            b.tvVad.setTextColor(ContextCompat.getColor(requireContext(), R.color.record_busy))
                        } else {
                            b.tvVad.text = if (sec > 0) "静音 ${sec} 秒 · 说完按停止" else "正在听您说…"
                            b.tvVad.setTextColor(ContextCompat.getColor(requireContext(), R.color.text_hint))
                        }
                    }
                }
            }

            /** 老人说完常忘记按停止：静音 90 秒自动收尾，同样给强提示 */
            override fun onSilenceStop() {
                uiHandler.post {
                    if (_b == null) return@post
                    if (state == State.RECORDING) finishRecording("silence")
                }
            }

            /**
             * 一段说完了（停顿 ≥8 秒 / 录音结束）：交出去编码 + 上传。
             * 这只是「把已经录好的那段送出门」，不动计时、不动按钮 ——
             * 页面上显示的仍是整段总时长（owner 明确要求）。
             */
            override fun onSpeechSegment(startByte: Long, endByte: Long, isLast: Boolean) {
                val sp = spool ?: return
                AppLog.i(
                    "RecordFragment",
                    "切段提交 ${(endByte - startByte) / 32000}秒 | isLast=$isLast"
                )
                sp.submit(startByte, endByte, isLast)
            }
        }

        renderIdle()
        renderGreeting()
        refreshPendingCard()
        refreshStats()
        refreshDrafts()
        loadRecentEvents()
        loadRecordings()
        paintRangeTabs()      // 统计数据交给 onResume 拉，避免开屏连发两次同样的请求
        refreshPipeline()
    }

    override fun onResume() {
        super.onResume()
        // 读设置页保存的统计范围（右上角齿轮改完立即生效）
        statRange = PageSettings.statRange(requireContext())
        paintRangeTabs()
        val pendingCount = UploadQueue.count(requireContext())
        AppLog.i("RecordFragment", "onResume 配置好=${Config.isConfigured(requireContext())} 待传=$pendingCount")
        // 回到前台顺手补传：上次没网/进程被杀留下的草稿
        if (Config.isConfigured(requireContext())) {
            if (pendingCount > 0) flushSilently()
            else UploadQueue.cleanup(requireContext())
        }
        refreshPendingCard()
        refreshDrafts()
        // 回到前台顺手对一次：昨天那段整理好了没有
        refreshPipeline()
        // 采访引导：先用本机缓存秒出「上次讲到哪」，后台拉最新
        loadInterviewSession()
        // 🔴 回到前台就跟电脑对一次成品（事件/录音/人物/图谱/统计）。
        // 手机只是看板，工作全在电脑上；任何一次打开都该看到电脑上最新那份。
        // 第一屏仍然先亮手机上存的那份（loadRecentEvents 内部就是先缓存后联网），不会白屏。
        if (Config.isConfigured(requireContext())) {
            viewLifecycleOwner.lifecycleScope.launch { syncFromPc(quiet = true) }
        } else {
            loadRecentEvents()
            loadRecordings()
        }
        startAutoRefresh()
    }

    override fun onPause() {
        autoRefreshJob?.cancel()
        autoRefreshJob = null
        super.onPause()
    }

    /** 后台自动提取完成后，前台每 5 分钟静默刷新一次最近事件/录音/流水线（采访对话不依赖事件流水线，不在这里刷） */
    private fun startAutoRefresh() {
        autoRefreshJob?.cancel()
        autoRefreshJob = viewLifecycleOwner.lifecycleScope.launch {
            while (isActive) {
                delay(300_000)
                if (_b == null || state == State.RECORDING) continue
                if (!Config.isConfigured(requireContext())) continue
                refreshPipeline()
                loadRecentEvents()
                loadRecordings()
            }
        }
    }

    /** 设置面板改完后的即时刷新（统计范围 + 各组折叠行数） */
    fun reloadSettings() {
        if (_b == null) return
        selectStatRange(PageSettings.statRange(requireContext()))
        refreshDrafts()
        loadRecentEvents()
    }

    /** 设置面板改完后重新拉录音列表（折叠行数变了立即生效） */
    fun reloadRecordings() {
        if (_b == null) return
        loadRecordings()
    }

    override fun onDestroyView() {
        waveformRunning = false
        uiHandler.removeCallbacks(waveformTick)
        pipelineJob?.cancel()
        extractJob?.cancel()
        autoRefreshJob?.cancel()
        autoRefreshJob = null
        currentPlayer?.release()
        currentPlayer = null
        stopSpeaking()
        captionJob?.cancel()
        captionJob = null
        tickJob?.cancel()
        pulse?.cancel()

        // 🔴 录音中退出页面：绝不 cancel() 静默丢弃整段录音。
        // 老人录到一半按了返回/切到别的 Activity，这段也必须先落草稿再走。
        // 声音 + 文字提示一给，他就不会以为"还在录"而对着一个停掉的麦继续讲。
        if (recorder.isRecording) {
            val wav = currentWav
            val dataMs = recorder.audioDataMs()
            recorder.stop()          // stop 会回填 WAV 头、保留已写数据；cancel 会 dataBytes=0
            context?.applicationContext?.let {
                RecordService.stop(it)
                AudioFocusHelper.abandon(it)
            }
            currentWav = null
            // 边录边传收尾：标记这段不再是「正在录」，并把 spool 里剩下的段传完
            wav?.let { UploadQueue.markRecordingEnd(it.nameWithoutExtension) }
            val sp = spool
            spool = null
            val appCtxLeaving = context?.applicationContext
            if (sp != null && appCtxLeaving != null) {
                // 视图马上就没了，不能在主线程等编码队列；交给 application 级协程
                App.instance.uploadScope.launch {
                    sp.awaitIdle(30_000)
                    if (Config.isConfigured(appCtxLeaving)) UploadQueue.flush(appCtxLeaving)
                }
            }
            state = State.IDLE
            Tone.silentMode = false
            keepScreenOn(false)
            if (wav != null && dataMs >= 400L && wav.length() > 44) {
                UploadQueue.save(wav, recordedAt, dataMs)
                AppLog.i("RecordFragment", "退出页面：录音已保存草稿 ${dataMs}ms | ${wav.length()}B")
                showRecordingStopped("leaving", dataMs, saved = true)
            } else {
                wav?.delete()
                showRecordingStopped("leaving", dataMs, saved = false)
            }
        }
        recorder.listener = null
        _b = null
        super.onDestroyView()
    }

    // ── 主按钮 ──────────────────────────────────────────────────
    private fun onMainButton() {
        when (state) {
            State.IDLE -> {
                pendingKind = "interview"
                if (ContextCompat.checkSelfPermission(
                        requireContext(), Manifest.permission.RECORD_AUDIO
                    ) == PackageManager.PERMISSION_GRANTED
                ) playCurrentGuidance()
                else permLauncher.launch(Manifest.permission.RECORD_AUDIO)
            }
            State.RECORDING -> finishRecording("manual")
        }
    }

    private fun onManualButton() {
        when (state) {
            State.IDLE -> {
                stopSpeaking()
                guidanceWaiting = false
                guidancePurpose = ""
                b.rowConfirm.visibility = View.GONE
                b.rowInterrupt.visibility = View.GONE
                pendingKind = "manual"
                if (ContextCompat.checkSelfPermission(
                        requireContext(), Manifest.permission.RECORD_AUDIO
                    ) == PackageManager.PERMISSION_GRANTED
                ) beginRecording()
                else permLauncher.launch(Manifest.permission.RECORD_AUDIO)
            }
            State.RECORDING -> togglePause()
        }
    }

    private val notifPermLauncher =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    private fun beginRecording() {
        stopSpeaking()
        recordingKind = pendingKind
        val wav = UploadQueue.newWavFile(requireContext())
        recordedAt = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).format(Date())
        if (!recorder.start(wav)) {
            wav.delete()
            toast("麦克风被占用，稍后再试")
            return
        }
        currentWav = wav
        state = State.RECORDING
        paused = false
        pauseStartedAt = 0L
        pausedTotalMs = 0L
        liveReplyText = ""
        captionCursor = 0L
        captionInFlight = false
        b.rowConfirm.visibility = View.GONE
        b.rowInterrupt.visibility = View.GONE
        b.tvInterviewStatus.visibility = View.VISIBLE
        b.tvInterviewStatus.text = if (recordingKind == "interview")
            "滴声后请开始说…" else "正在录音，说完点「结束录音」"
        b.btnManual.isEnabled = true
        b.btnManual.text = "暂停"
        if (recordingKind == "interview") {
            b.boxReply.visibility = View.VISIBLE
            b.tvReplyText.text = "正在听您说…"
            startCaptionLoop()
        }

        // A1：前台服务 + 音频焦点。麦克风已经在采音后才启动服务
        val appCtx = requireContext().applicationContext
        if (Build.VERSION.SDK_INT >= 33 && ContextCompat.checkSelfPermission(
                appCtx, Manifest.permission.POST_NOTIFICATIONS
            ) != PackageManager.PERMISSION_GRANTED
        ) {
            // 没给通知权限也照常录；前台服务仍会运行，只是通知栏看不到
            notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
        RecordService.start(appCtx)
        AudioFocusHelper.request(appCtx)

        // 边录边传：这段 WAV 先标记成「正在录」，上传队列不许碰它（头还是占位、数据还在长）
        val id = wav.nameWithoutExtension
        UploadQueue.markRecordingStart(id)
        spool = SegmentSpool(requireContext().applicationContext, wav, id, recordedAt)

        // 录音期间：屏幕常亮（防老人看着看着灭了以为坏了）+ 提示音静默（防录进去）
        keepScreenOn(true)
        Tone.silentMode = true

        b.btnRecord.text = "结束录音"
        tintRecordButton(R.color.record_busy)
        // 状态圈：◉ 换成计时器。按钮本身不动 ——— 录音反馈只往下长，
        // 否则一按录音整卡变高、按钮跳位，手指得重新找（这是上一版的体验硬伤）
        b.tvRingGlyph.visibility = View.GONE
        b.tvTimer.visibility = View.VISIBLE
        b.tvTimer.text = "00:00"
        b.pulseRing.visibility = View.VISIBLE
        b.tvStatus.visibility = View.GONE

        // 波形 + VAD 状态：让「麦克风在采音」一眼可见
        b.waveform.clear()
        b.waveform.visibility = View.VISIBLE
        b.tvVad.visibility = View.VISIBLE
        b.tvVad.text = "正在听您说…"
        b.tvVad.setTextColor(ContextCompat.getColor(requireContext(), R.color.warm_accent))
        waveformRunning = true
        uiHandler.removeCallbacks(waveformTick)
        uiHandler.post(waveformTick)

        startPulse()
        startTick()
    }

    /**
     * 录音停止的统一提示（2026-11-25 用户明确要求：所有退出都要有图像+声音）。
     *
     * 原来只有 Toast 一闪而过，老人常常根本没看见，以为还在录，
     * 结果后面讲的话全没记下来。现在改成：
     *   - 声音：两声下行「叮—咚」，跟上传成功的通知铃声明显不同；
     *   - 图像：大字对话框写明「为什么停、录了多久、东西存哪了」，点「知道了」才消失。
     *
     * @param reason 停止原因（手动/静音/退出页面）
     * @param ms 本段真实录音毫秒数
     * @param saved 是否已成功存成草稿（false 时提示录音太短没存下）
     */
    private fun showRecordingStopped(reason: String, ms: Long, saved: Boolean) {
        // leaving 是视图正在销毁时进来的，isAdded 已经可能为 false —— 这一条不能拦
        if (!isAdded && reason != "leaving") return
        val ctx = context ?: App.instance.applicationContext
        val sec = ms / 1000
        val dur = if (sec >= 60) "${sec / 60}分${sec % 60}秒" else "${sec}秒"
        val detail = when {
            !saved -> "这段只有 $dur，太短了没存下来。请靠近麦克风再录一次。"
            reason == "manual" -> "您按了停止。录了 $dur，已经存好，可以回放和上传。"
            reason == "silence" -> "静音 90 秒自动收尾了。这 $dur 已经存好；" +
                    "要是还没讲完，按录音接着说就行。"
            reason == "leaving" -> "您离开了录音页，录音已经自动收尾并保存（$dur）。" +
                    "不会丢，回来看「本机录音」就能找到。"
            else -> "录音已停止（$dur），已经存好。"
        }
        AppLog.i("RecordFragment", "录音停止提示 reason=$reason dur=${ms}ms saved=$saved")
        // 声音兜底：只要走到这里录音一定已经停了，强制解除静默，保证提示音一定响。
        // 不能依赖调用方记得先解静默——「所有退出都要有声音」是硬要求。
        Tone.silentMode = false
        Tone.recordStopped(ctx)
        // 图像：leaving 时视图正在销毁，弹 dialog 会 WindowLeaked，改用长时间 Toast；
        // 其余情况弹不可取消的大字对话框，必须点「知道了」才消失。
        if (reason == "leaving" || !isAdded) {
            Toast.makeText(ctx.applicationContext, detail, Toast.LENGTH_LONG).show()
        } else {
            AlertDialog.Builder(ctx)
                .setTitle("录音已停止")
                .setMessage(detail)
                .setCancelable(false)
                .setPositiveButton("知道了", null)
                .show()
        }
    }

    private fun finishRecording(reason: String = "manual") {
        if (state != State.RECORDING) return
        stopPulse()
        tickJob?.cancel()
        waveformRunning = false
        uiHandler.removeCallbacks(waveformTick)

        // 🔴 stop() 里不清空 dataBytes / hasSpoken，所以这里读到的是本段的真实数据
        val wav = currentWav
        val dataMs = recorder.audioDataMs()
        val spoke = recorder.hasDetectedSpeech()
        recorder.stop()          // 内部会把最后一段也交给 spool（isLast=true）
        // A1：录音已停，前台服务/音频焦点同步释放
        val stopCtx = requireContext().applicationContext
        RecordService.stop(stopCtx)
        AudioFocusHelper.abandon(stopCtx)
        currentWav = null
        wav?.let { UploadQueue.markRecordingEnd(it.nameWithoutExtension) }
        // 🔴 2026-12-04：必须在这里复位状态机。此前只靠 renderIdle() 改按钮文字，
        // state 仍是 RECORDING；下一次点击走 finishRecording() 直接 return，
        // 表现就是「录完上传后不能再录」。上传本身从来没有锁按钮。
        state = State.IDLE

        // 先解除静默再给反馈音，否则自己播的提示音也听不见
        Tone.silentMode = false
        keepScreenOn(false)
        b.waveform.visibility = View.GONE
        b.tvVad.visibility = View.GONE

        // 🔴 修 bug：此前用墙钟 ms<1000 判「太短」，AudioRecord 初始化/首帧延迟会让
        // 墙钟走了 1 秒却没数据，说了话也被丢。改用真实 PCM 数据时长；VAD 只用于提示，
        // 不参与删除判定（避免声音小/方言被误杀）。400ms 真实数据 ≈ 误触级别。
        captionJob?.cancel()
        captionJob = null
        if (wav == null || dataMs < 400L || wav.length() <= 44) {
            wav?.delete()
            renderIdle()
            if (recordingKind == "interview") b.boxReply.visibility = View.GONE
            showRecordingStopped(reason, dataMs, saved = false)
            refreshDrafts()
            return
        }

        // 数据够但没检测到说话：仍然保留（宁可让用户回放发现是空的，也不要误丢）
        val saved = UploadQueue.save(wav, recordedAt, dataMs)
        AppLog.i("RecordFragment", "录音完成保存草稿 ${saved.id} | ${wav.length()}B | ${dataMs}ms | 说话=$spoke")
        val wasInterview = recordingKind == "interview"
        renderIdle()
        refreshPendingCard()
        refreshDrafts()
        if (wasInterview) {
            Tone.silentMode = false
            try { Tone.recordStopped(requireContext().applicationContext) } catch (_: Exception) {}
            flushFinalCaption(wav, dataMs * 32)
            showConfirmFlow()
        } else {
            // 🔴 先给明确提示，再上传。老人必须先知道「停了、存好了」，才不会继续对着停止的麦说话
            showRecordingStopped(reason, dataMs, saved = true)
            b.boxReply.visibility = View.GONE
        }
        // 上传只是把这段送出去，不是录音的一部分：不锁按钮、不改状态
        startUpload(null)
    }

    // ── 上传 ────────────────────────────────────────────────────
    /**
     * 唯一的上传入口。**永远不接管录音按钮。**
     *
     * 🔴 2026-11-30 修的 bug（owner 报的）：
     *   「录音 30 分钟会自动停止，然后开始上传，这时候再点录音都没反应。」
     *   原因是三个上传函数都会 `state = State.BUSY` + `btnRecord.isEnabled = false`，
     *   一段 57MB 的录音走隧道要传好几分钟，这几分钟里录音按钮是死的。
     *   上传和录音本来就是两件互不相干的事，没有任何理由互相锁。
     *
     * 现在的行为：
     *   - 录完立刻起一个后台任务传，界面只在这张卡上写一行进度；
     *   - 用户马上再按录音，照录不误；两段可以同时（前一段传、后一段录）；
     *   - 列表每 0.9 秒刷一次，待传 → 上传中 → 已传 肉眼可见在动。
     */
    private fun startUpload(announce: String? = null) {
        if (_b == null) return
        // 🔴 上传活在 application 级协程域里，页面可能中途被销毁。
        // 所以先把 application context 抓出来，里面绝不能再调 requireContext()，
        // 否则「传着传着用户返回上一页」就是 IllegalStateException 闪退。
        val appCtx = requireContext().applicationContext
        if (!Config.isConfigured(appCtx)) {
            refreshPendingCard()
            refreshDrafts()
            return
        }
        if (uploadJob?.isActive == true) {
            // 已经有一轮在传。不新开协程，但打个标记：那一轮收尾前会再补跑一次，
            // 把刚录的这段带上 —— 否则它要等到下次进页面才传。
            uploadAgain = true
            if (announce != null) toast(announce)
            return
        }
        b.tvStatus.visibility = View.VISIBLE
        b.tvStatus.setText(R.string.record_uploading)

        // application 级协程域：切到微信/锁屏也继续传，不能断在半路
        uploadJob = App.instance.uploadScope.launch {
            // 边传边刷列表：让「上传中」这个状态真的看得见（否则用户只觉得卡住）
            val ticker = launch {
                while (isActive) {
                    delay(900)
                    withContext(Dispatchers.Main) {
                        if (_b != null) {
                            refreshDrafts()
                            refreshPendingCard()
                        }
                    }
                }
            }

            var ok = 0
            var fail: Int
            // 🔴 先把「边录边传」队列里剩下的段处理完：刚停止的那一段正在编码/上传，
            //    不等它就直接 flush 会和它抢同一个 index，服务端会收到乱序的段。
            val sp = spool
            spool = null
            sp?.awaitIdle(30_000)
            do {
                uploadAgain = false
                val r = UploadQueue.flush(appCtx)   // 内部有互斥锁，串行执行
                ok += r.first
                fail = r.second                      // do-while 至少跑一轮，这里必定已赋值
            } while (uploadAgain)

            ticker.cancel()

            withContext(Dispatchers.Main) {
                if (_b != null) {
                    // 🔴 绝不能在这里调 renderIdle()：用户可能已经又开始录了，
                    // 那会把计时/波形/按钮文字全部重置成「未录音」的样子。
                    b.tvStatus.visibility = View.GONE
                    refreshPendingCard()
                    refreshDrafts()
                    refreshStats()
                    if (ok > 0) {
                        loadRecentEvents()
                        loadRecordings()
                        refreshPipeline()
                        loadStatData()
                    }
                    announce?.let { toast(it) }
                    if (ok == 0 && fail > 0) toast(getString(R.string.record_upload_failed))
                }
            }
            // 传上去之后后端要排队做转写+事件抽取，盯到它干完（不动 UI）
            if (ok > 0) awaitPcSettled()
        }
    }

    /** 「全部上传」：把待传 + 失败的都走一遍 */
    private fun uploadAllPending() {
        if (_b == null) return
        if (!Config.isConfigured(requireContext())) {
            toast("还没设置上传凭证，去设置里登录后再传")
            return
        }
        val pending = UploadQueue.pending(requireContext())
        if (pending.isEmpty()) {
            toast("没有待上传的录音")
            return
        }
        // 2026-12-06 起没有「太大传不上去」这回事：先在手机端转 AAC，再按停顿切段，
        // 一段几百 KB。全部照传。
        startUpload("正在后台传，您可以照常录音")
    }

    private fun flushSilently() {
        startUpload(null)
    }

    private fun retryPending() {
        val list = UploadQueue.pending(requireContext())
        if (list.isEmpty()) {
            refreshPendingCard()
            refreshDrafts()
            return
        }
        if (!Config.isConfigured(requireContext())) {
            toast("还没设置上传凭证")
            return
        }
        if (uploadJob?.isActive == true) {
            toast("正在传了，稍等一下")
            return
        }
        startUpload(null)
    }

    // ── 渲染 ────────────────────────────────────────────────────
    private fun renderIdle() {
        if (_b == null) return
        b.btnRecord.text = "采访引导"
        tintRecordButton(R.color.warm_primary)
        b.btnManual.text = "直接录"
        b.btnManual.isEnabled = true
        paused = false
        pauseStartedAt = 0L
        b.rowConfirm.visibility = View.GONE
        b.rowInterrupt.visibility = View.GONE
        // 静置时把「按一下，慢慢说」显出来 —— 老人第一次打开不知道该干什么，
        // 光一个大按钮不够。这句和鸿蒙端同一位置同一句（2026-12-06 对齐）。
        b.tvStatus.visibility = View.VISIBLE
        b.tvStatus.setText(R.string.record_hint_idle)
        // 状态圈回到 ◉；计时、呼吸圈、波形、VAD 全部收起（GONE 而不是 INVISIBLE：
        // 静置时不该留三行空白把卡片撑高）
        b.tvTimer.visibility = View.GONE
        b.tvRingGlyph.visibility = View.VISIBLE
        b.pulseRing.visibility = View.GONE
        b.waveform.visibility = View.GONE
        b.tvVad.visibility = View.GONE
        Tone.silentMode = false
        keepScreenOn(false)
    }

    /** 录音时保持屏幕常亮；不这样老人会说「说着说着屏幕黑了，是不是坏了」 */
    private fun keepScreenOn(on: Boolean) {
        val w = activity?.window ?: return
        if (on) w.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else w.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    /** MaterialButton 必须走 backgroundTintList，直接 setBackgroundColor 会把圆角吃掉 */
    private fun tintRecordButton(colorRes: Int) {
        b.btnRecord.backgroundTintList = ColorStateList.valueOf(
            ContextCompat.getColor(requireContext(), colorRes)
        )
    }

    private fun startTick() {
        tickJob?.cancel()
        val started = System.currentTimeMillis()
        tickJob = viewLifecycleOwner.lifecycleScope.launch {
            while (isActive) {
                // _b 在 onDestroyView 里被置空，而协程要到视图销毁后才取消；
                // 中间这一拍必须自己挡一下，否则 timer 会 NPE 闪退
                val views = _b ?: break
                val now = System.currentTimeMillis()
                val ref = if (paused && pauseStartedAt > 0L) pauseStartedAt else now
                val s = ((ref - started - pausedTotalMs).coerceAtLeast(0L)) / 1000
                // 2026-11-30：取消 30 分钟上限后可能录到一个多小时，
                // 到小时就切成 H:MM:SS，「90:00」那种读起来不对。
                views.tvTimer.text = if (s >= 3600) {
                    String.format(Locale.US, "%d:%02d:%02d", s / 3600, s % 3600 / 60, s % 60)
                } else {
                    String.format(Locale.US, "%02d:%02d", s / 60, s % 60)
                }
                delay(200)
            }
        }
    }

    private fun startPulse() {
        pulse?.cancel()
        pulse = ValueAnimator.ofFloat(0.9f, 1.08f).apply {
            duration = 1200
            repeatCount = ValueAnimator.INFINITE
            repeatMode = ValueAnimator.REVERSE
            interpolator = AccelerateDecelerateInterpolator()
            addUpdateListener {
                b.pulseRing.scaleX = it.animatedValue as Float
                b.pulseRing.scaleY = it.animatedValue as Float
            }
            start()
        }
    }

    private fun stopPulse() {
        pulse?.cancel()
        pulse = null
    }

    private fun refreshPendingCard() {
        if (_b == null) return
        val n = UploadQueue.count(requireContext())
        if (n > 0) {
            b.cardPending.visibility = View.VISIBLE
            b.cardPending.text = getString(R.string.record_pending_fmt, n)
        } else {
            b.cardPending.visibility = View.GONE
        }
    }

    /** 本地录音列表 + 计数 + 空态 + 全部上传按钮 */
    private fun refreshDrafts() {
        if (_b == null) return
        val list = UploadQueue.listDrafts(requireContext())
        allDrafts = list
        draftAdapter.submit(foldDrafts?.take(list) ?: list)
        foldDrafts?.refresh(list.size)
        b.tvDraftCount.text = "${list.size} 段"
        b.tvDraftEmpty.visibility = if (list.isEmpty()) View.VISIBLE else View.GONE
        b.draftRecycler.visibility = if (list.isEmpty()) View.GONE else View.VISIBLE
        // 「全部上传」按钮只在真有没传的时候出现，并把段数写在按钮上 ——
        // 老人不用去别处数还剩几段。
        // 2026-12-06：不再有「太大等 USB」的分支，待传的就是能传的。
        val pending = UploadQueue.count(requireContext())
        b.btnUploadAll.visibility = if (pending > 0) View.VISIBLE else View.GONE
        b.btnUploadAll.text = "↑  上传 $pending 段"
    }

    private fun refreshStats() {
        if (!Config.isConfigured(requireContext())) {
            // 录音是本地功能，未登录也要让老人放心用 —— 明确告诉他录音会存手机
            b.tvStats.text = getString(R.string.record_offline_hint)
            // 未登录也照本机缓存把统计算出来：否则统计卡只剩柱图内一句「还没有记录」，
            // 和鸿蒙端（有「这 N 天还没说过，今天来一段？」摘要）不一致。
            renderStats()
            return
        }
        viewLifecycleOwner.lifecycleScope.launch {
            Api(requireContext()).stats().onSuccess { u ->
                if (_b == null) return@onSuccess
                b.tvStats.text = "已记录 ${u.recordings} 段 · ${u.events} 件事"
            }
        }
    }

    // ── 打字口述：说不出口 / 想把一件事写清楚 ────────────────────
    private fun openTextComposer() {
        if (!Config.isConfigured(requireContext())) {
            toast("还没设置上传凭证，去设置里登录后再写")
            return
        }
        val d = resources.displayMetrics.density
        val pad = (14 * d).toInt()
        val input = EditText(requireContext()).apply {
            hint = "想到什么写什么，不用讲究顺序"
            setTextColor(ContextCompat.getColor(context, R.color.text_primary))
            setHintTextColor(ContextCompat.getColor(context, R.color.text_hint))
            textSize = 16f
            gravity = Gravity.TOP
            minLines = 5
            maxLines = 12
            setPadding(pad, pad, pad, pad)
            inputType = InputType.TYPE_CLASS_TEXT or
                InputType.TYPE_TEXT_FLAG_MULTI_LINE or
                InputType.TYPE_TEXT_FLAG_CAP_SENTENCES
            background = GradientDrawable().apply {
                cornerRadius = 12f * d
                setColor(ContextCompat.getColor(context, R.color.bg_card))
                setStroke(1, ContextCompat.getColor(context, R.color.divider))
            }
        }
        val wrap = FrameLayout(requireContext()).apply {
            setPadding(pad, pad / 2, pad, 0)
        }
        wrap.addView(
            input,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.WRAP_CONTENT,
            )
        )
        val dlg = AlertDialog.Builder(requireContext())
            .setTitle("打字说一段")
            // 说明「写的东西和录音一样有用」，否则老人以为打字是次一等的方式
            .setMessage("写下来和说出来一样，都会整理进您的人生记录。")
            .setView(wrap)
            .setNegativeButton("取消", null)
            .setPositiveButton("保存", null)
            .create()
        dlg.setOnShowListener {
            // 手动接管：内容太短时不关闭对话框，免得白写一遍
            dlg.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val text = input.text.toString().trim()
                if (text.length < 2) {
                    toast("再多写几个字吧")
                } else {
                    dlg.dismiss()
                    submitText(text)
                }
            }
        }
        dlg.show()
    }

    private fun submitText(text: String) {
        if (_b == null) return
        // 🔴 同上：写文字也不该锁住录音按钮。老人可以一边等它存一边按录音接着讲。
        b.tvStatus.visibility = View.VISIBLE
        b.tvStatus.setText(R.string.record_uploading)
        viewLifecycleOwner.lifecycleScope.launch {
            val r = Api(requireContext()).uploadText(
                text,
                recordedAt = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).format(Date()),
            )
            if (_b == null) return@launch
            if (state == State.IDLE) {
                // 回到静置态：把「按一下，慢慢说」换回来，不是整行藏掉
                b.tvStatus.visibility = View.VISIBLE
                b.tvStatus.setText(R.string.record_hint_idle)
            }
            r.onSuccess { up ->
                toast("存好了，${up.chars} 个字已收下")
                Tone.success(requireContext())
                loadRecentEvents()
                loadRecordings()
                refreshStats()
                refreshPipeline()
                awaitPcSettled()
            }.onFailure { e ->
                toast("没存上：${e.message ?: "未知原因"}")
            }
        }
    }

    // ── 统计：这 7 天 / 30 天说了多少 ─────────
    private fun selectStatRange(days: Int) {
        if (_b == null) return
        statRange = days
        paintRangeTabs()
        // 数据由 loadRecordings() 统一拉（它同时喂「录音记录」和这张图，省一次请求）
        if (allRecordings.isEmpty()) loadStatData() else renderStats()
    }

    private fun paintRangeTabs() {
        if (_b == null) return
        val on = ContextCompat.getColor(requireContext(), R.color.text_on_primary)
        val off = ContextCompat.getColor(requireContext(), R.color.text_secondary)
        val is7 = statRange == 7
        b.tabRec7.background =
            if (is7) ContextCompat.getDrawable(requireContext(), R.drawable.bg_tab_active) else null
        b.tabRec7.setTextColor(if (is7) on else off)
        b.tabRec7.typeface = if (is7) Typeface.DEFAULT_BOLD else Typeface.DEFAULT
        b.tabRec30.background =
            if (is7) null else ContextCompat.getDrawable(requireContext(), R.drawable.bg_tab_active)
        b.tabRec30.setTextColor(if (is7) off else on)
        b.tabRec30.typeface = if (is7) Typeface.DEFAULT else Typeface.DEFAULT_BOLD
    }

    /**
     * 「上次讲到哪」——口述连续性的核心引导。
     * 取不到 / 没历史时整卡 GONE，绝不能挡住录音主流程，也不弹错。
     */
    private fun loadContinuation() {
        if (_b == null) return
        if (!Config.isConfigured(requireContext())) {
            b.cardContinuation.visibility = View.GONE
            return
        }
        viewLifecycleOwner.lifecycleScope.launch {
            Api(requireContext()).continuation().onSuccess { c ->
                if (_b == null) return@onSuccess
                renderContinuation(c)
            }.onFailure {
                if (_b == null) return@onFailure
                b.cardContinuation.visibility = View.GONE   // 引导失败就藏起来，不影响录音
            }
        }
    }

    private fun renderContinuation(c: com.yishu.memoir.net.Continuation) {
        // 没有转写稿但有事件也要显示：事件是成品，转写稿是会被滚动清理的中间文件
        if (!c.hasAnything) {
            b.cardContinuation.visibility = View.GONE
            return
        }
        b.cardContinuation.visibility = View.VISIBLE

        val last = c.last
        if (last != null) {
            b.tvContTime.visibility = View.VISIBLE
            b.tvContTime.text = "上次 · " + last.timeLabel +
                if (last.duration > 0) {
                    val sec = last.duration
                    " · " + if (sec >= 3600) "${sec / 3600}小时${sec % 3600 / 60}分"
                    else if (sec >= 60) "${sec / 60}分${sec % 60}秒"
                    else "${sec}秒"
                } else ""
        } else {
            b.tvContTime.visibility = View.GONE
        }
        b.tvContHint.text = c.hint.ifBlank { "接着上次讲吧" }

        // 🔴 2026-12-07：owner 要能「看到上次说到哪句，后面才能接上」。
        //    原话尾巴和事件列表并存：原话=讲到哪句，事件=讲过哪些事。
        val words = last?.lastWords?.trim().orEmpty()
        if (words.isBlank()) {
            b.tvContLastWords.visibility = View.GONE
        } else {
            b.tvContLastWords.visibility = View.VISIBLE
            val tail = if (words.length > 120) "…" + words.takeLast(118) else words
            b.tvContLastWords.text = "上次说到：$tail"
        }

        // 🔴 2026-11-30：正文改成「最近记下的几件事」，不再贴转写原文。
        // owner：「适合多列几个最近记录的事件，而不是原文。」
        val events = c.recentEvents
        if (events.isNotEmpty()) {
            b.tvContEventsTitle.visibility = View.VISIBLE
            b.tvContEvents.visibility = View.VISIBLE
            b.tvContEvents.setTextColor(ContextCompat.getColor(requireContext(), R.color.text_primary))
            b.tvContEvents.text = events.joinToString("\n") { e ->
                val meta = listOfNotNull(
                    e.chapter.takeIf { it.isNotBlank() },
                    "待确认".takeIf { e.pending },
                ).joinToString(" · ")
                val body = if (e.summary.length > 40) e.summary.take(40) + "…" else e.summary
                "• " + body + if (meta.isNotBlank()) "（$meta）" else ""
            }
        } else {
            // 降级：电脑那边还是老版本（没 recent_events）时，别让这张卡变成一片空白，
            // 退回显示上次结尾那句原话 —— 有内容看总比空着强。
            if (words.isBlank()) {
                b.tvContEventsTitle.visibility = View.GONE
                b.tvContEvents.visibility = View.GONE
            } else {
                b.tvContEventsTitle.visibility = View.GONE
                b.tvContEvents.visibility = View.VISIBLE
                b.tvContEvents.setTextColor(ContextCompat.getColor(requireContext(), R.color.text_secondary))
                b.tvContEvents.text = if (words.length > 120) "…" + words.takeLast(118) else "“$words”"
            }
        }

        // 未结束话题：只看「上次明确说要接着讲」的那几句（没有就整块隐藏）
        val lines = ArrayList<String>()
        c.openThreads.take(2).forEach { lines.add("• $it") }
        if (lines.isEmpty()) {
            b.tvContThreads.visibility = View.GONE
        } else {
            b.tvContThreads.visibility = View.VISIBLE
            b.tvContThreads.text = lines.joinToString("\n")
        }
    }

    /**
     * 统计数据源：优先复用 loadRecordings() 已经拉回来的那份，其次读手机缓存。
     * 不再单独发请求 —— 同一个 /recordings 一份数据喂两处（录音记录 + 这张图）。
     */
    private fun loadStatData() {
        if (_b == null) return
        val cached = Api(requireContext()).recordingsCached()
        if (!cached.isNullOrEmpty()) {
            allRecordings = cached
            renderStats()
            return
        }
        if (!Config.isConfigured(requireContext())) {
            b.recStatSummary.text = getString(R.string.record_offline_hint)
            b.recChart.setData(IntArray(0), emptyList(), "登录后显示")
            return
        }
        viewLifecycleOwner.lifecycleScope.launch {
            Api(requireContext()).recordings(limit = 300).onSuccess { list ->
                if (_b == null) return@onSuccess
                allRecordings = list
                renderStats()
            }.onFailure {
                if (_b == null) return@onFailure
                b.recStatSummary.text = "统计暂时取不到"
                b.recChart.setData(IntArray(0), emptyList(), "统计暂时取不到")
            }
        }
    }

    /** 按天分桶：最后一格是今天，往前推 N 天 */
    private fun renderStats() {
        if (_b == null) return
        val days = statRange
        val fmt = SimpleDateFormat("yyyy-MM-dd", Locale.US)
        val buckets = IntArray(days)
        val idx = HashMap<String, Int>(days)
        val labels = ArrayList<String>(days)
        for (i in 0 until days) {
            val c = Calendar.getInstance()
            c.add(Calendar.DAY_OF_YEAR, -(days - 1 - i))
            idx[fmt.format(c.time)] = i
            if (days <= 7) labels.add("${c.get(Calendar.MONTH) + 1}/${c.get(Calendar.DAY_OF_MONTH)}")
        }

        var segs = 0
        var secs = 0
        // 🔴 重复上传去重（2026-11-27 用户报 BUG）：同一段录音曾因回执丢失被传 6 次，
        //    worker 只把最早那条转写、其余标 status=duplicate，但统计曾把它们全算进去
        //    （一条 30 分钟录音被算成 180 分钟）。这里双重保险：
        //    ① 显式标了 duplicate 的不计；
        //    ② 再按「录音时间 + 时长」指纹去重，防止历史上漏标的重复混进来。
        //    口径与后端 worker._fold_duplicates / chunked_upload 查重一致。
        val seen = HashSet<String>()
        for (r in allRecordings) {
            if (r.isDuplicate) continue
            val fingerprint = "${r.recordedAt}|${r.durationSec}"
            if (!seen.add(fingerprint)) continue
            // 后端给的是 isoformat，前 10 位就是日期
            val i = idx[r.recordedAt.take(10)] ?: continue
            buckets[i]++
            segs++
            secs += r.durationSec
        }
        val mins = (secs + 59) / 60
        b.recStatSummary.text = when {
            segs == 0 -> "这 $days 天还没说过，今天来一段？"
            mins <= 0 -> "这 $days 天：说了 $segs 段"
            else -> "这 $days 天：说了 $segs 段 · 一共 $mins 分钟"
        }
        // 空态文案由上面的 recStatSummary 说，柱图里不再重复一句（否则同义两行）
        b.recChart.setData(buckets, labels, "")
    }

    // ── 更新记忆：手机上的第二个命令（第一个是上传）──────────────
    /**
     * 用户对手机端的定位（2026-11-26 原话）：
     *   「手机上就一个命令，第一查看上传的部分，上传了默认电脑就转写过了。
     *     第二，手机上点一下更新记忆，就应该把转写的事件提取出来，
     *     成为记忆图谱的一部分进行刷新。」
     *
     * 所以这个按钮不是「补救手段」，而是常驻的第二个命令：
     *   ① 电脑上还有转写好的段落没整理 → 顺手催一下（多数时候后台已经自动做完了）
     *   ② 不管有没有催，都把最新成品拉回来刷新（事件 / 图谱 / 录音 / 人物）
     *
     * 按钮始终在，不再「有事才出现」—— 老人不用猜什么时候该点。
     */
    private fun refreshMemoryButton() {
        if (_b == null) return
        if (!Config.isConfigured(requireContext())) {
            b.btnExtract.visibility = View.GONE
            return
        }
        viewLifecycleOwner.lifecycleScope.launch {
            Api(requireContext()).extractPending().onSuccess { p ->
                if (_b == null) return@onSuccess
                b.btnExtract.visibility = View.VISIBLE
                b.btnExtract.isEnabled = true
                b.btnExtract.text = when {
                    p.hasWork -> "↻ 更新记忆（电脑上有 ${p.transcribed} 段待整理）"
                    p.asrPending > 0 -> "↻ 更新记忆（电脑正在转写 ${p.asrPending} 段）"
                    else -> "↻ 更新记忆"
                }
            }.onFailure {
                // 老后端没这个接口也照样能用 —— 至少能把成品拉回来
                if (_b != null) {
                    b.btnExtract.visibility = View.VISIBLE
                    b.btnExtract.isEnabled = true
                    b.btnExtract.text = "↻ 更新记忆"
                }
            }
        }
    }

    private fun doUpdateMemory() {
        if (_b == null) return
        val ctx = context ?: return
        // ① 操作必有反馈：立刻变样子，不等网络
        b.btnExtract.isEnabled = false
        b.btnExtract.text = "正在更新…"
        extractJob?.cancel()
        extractJob = viewLifecycleOwner.lifecycleScope.launch {
            val before = Api(ctx).timelineRecentCached()?.size ?: 0
            // ② 先把电脑上最新成品拉回来 —— 这一步无论如何都做
            syncFromPc(quiet = true)
            if (_b == null) return@launch
            // ③ 还有没整理的，顺带催一下；都整理过了就直接报结果
            val pend = Api(ctx).extractPending().getOrNull()
            if (pend != null && pend.hasWork) {
                b.btnExtract.text = "电脑正在整理 ${pend.transcribed} 段…"
                // 先记下「已有的最新一条 extract」，轮询时只认比它新的那条 ——
                // 否则历史任务会让本次判断失真（2026-12-01）
                val prevJobId = Api(ctx).jobs(limit = 10).getOrNull().orEmpty()
                    .filter { it.jobType == "extract" }
                    .maxByOrNull { it.createdAt }?.id
                Api(ctx).extractNow().onSuccess { (_, note) ->
                    if (_b != null) toast(note)
                    waitExtractDone(ctx, before, prevJobId)
                }.onFailure { e ->
                    if (_b == null) return@onFailure
                    // 409「整理功能没打开」这类原话要给人看，别吞成「服务器出错了」
                    toast(e.message ?: "已经拉到最新，但这段还没整理")
                    refreshMemoryButton()
                }
            } else {
                refreshMemoryButton()
                val still = pend?.asrPending ?: 0
                toast(
                    if (still > 0) "电脑还在转写 $still 段，转完再点一次"
                    else "已经是最新的了"
                )
                loadRecentEvents()
                loadRecordings()
            }
        }
    }

    /**
     * 等这次整理真的结束再刷新，而不是排进队就当成功。
     * 结束的标志：**本次**那条 extract 任务不再 running/queued。
     *
     * 🔴 2026-12-01 两处修正：
     *   ① 用「点击前已有的最新任务 id」把本次任务认出来。原先只取最新一条 extract，
     *      队列里有旧任务时会把别人的状态当成本次的，白等或者提前放弃。
     *   ② 等待上限 180s → 600s。长录音改成小块抽取后（4276 字切 4 块），
     *      串行跑完要 4 分钟左右，180s 必然先超时 —— 用户就会看到「还在整理」。
     */
    private suspend fun waitExtractDone(
        ctx: android.content.Context,
        beforeCount: Int,
        prevJobId: String?,
    ) {
        var waited = 0
        var seen = false
        var idleRounds = 0
        while (waited < 600 && isAdded) {
            delay(4000)
            waited += 4
            val jobs = Api(ctx).jobs(limit = 10).getOrNull().orEmpty()
            // 只看**这次新出现**的那条 extract
            val latest = jobs.filter { it.jobType == "extract" && it.id != prevJobId }
                .maxByOrNull { it.createdAt }
            if (latest != null && latest.isRunning) {
                seen = true
                idleRounds = 0
                if (_b != null) {
                    val pct = if (latest.progress in 1..99) " ${latest.progress}%" else ""
                    b.btnExtract.text = "电脑正在整理成事件$pct…"
                }
                continue
            }
            // 刚入队时可能还查不到（请求刚发出去，列表还没刷新），多给几轮时间再放弃
            if (!seen && latest == null) {
                idleRounds++
                if (idleRounds >= 5) break
                continue
            }
            if (_b == null) return
            if (latest != null && latest.isFailed) {
                // 结果必说清：不能只说「没成功」。取错误里最像人话的那一小段
                val why = latest.error
                    .substringAfterLast("：", latest.error)
                    .substringAfterLast(": ", latest.error)
                    .trim()
                    .take(40)
                toast(
                    if (why.isNotBlank()) "这次没整理成功：$why"
                    else "这次整理没成功，过一会儿再点一次"
                )
                refreshMemoryButton()
                return
            }
            // ③ 结果必说清：真的整理出几条，就明说几条
            val now = Api(ctx).timeline(includePending = true, limit = 300, sort = "recent")
                .getOrNull()?.size ?: beforeCount
            val added = (now - beforeCount).coerceAtLeast(0)
            // 成品必须和电脑一致：把事件/录音/人物/图谱/统计一起对一遍再收尾
            syncFromPc(quiet = true)
            if (_b == null) return
            // 按钮常驻（它是手机上的第二个命令，不是「有事才出现」的补救）
            refreshMemoryButton()
            toast(
                when {
                    added > 0 -> "电脑整理好了，新记下 $added 件事，已同步到手机"
                    // 0 新增不一定是没事：可能这段确实没讲新东西，也可能是电脑没读出来
                    else -> "电脑整理完了，这次没有新的事"
                }
            )
            refreshPipeline()
            return
        }
        // 超时没收尾：别装作成功，说清楚还在跑
        if (_b != null) {
            refreshMemoryButton()
            b.btnExtract.text = "还在整理，过一会儿点一下「更新记忆」"
            b.btnExtract.isEnabled = true
        }
    }

    // ── 后台处理进度：那段录音整理成事件了没有 ──────────────────
    private fun refreshPipeline() {
        if (_b == null) return
        // 顺手对一次「有没有转写好的段落可以整理」，按钮跟着进度出现/收起
        refreshMemoryButton()
        if (!Config.isConfigured(requireContext())) {
            b.tvPipeline.visibility = View.GONE
            return
        }
        pipelineJob?.cancel()
        pipelineJob = viewLifecycleOwner.lifecycleScope.launch {
            var attempts = 0
            var sawRunning = false
            while (isActive) {
                val list = Api(requireContext()).jobs(limit = 5).getOrNull().orEmpty()
                if (_b == null) return@launch
                val running = list.filter { it.isRunning }
                val failed = list.firstOrNull { it.isFailed }
                when {
                    running.isNotEmpty() -> {
                        sawRunning = true
                        val j = running.first()
                        val pct = if (j.progress in 1..99) " ${j.progress}%" else ""
                        // 主体必须写「电脑」：转写/整理都在 PC 服务里跑，手机只是看板
                        b.tvPipeline.text = "电脑正在${j.label}$pct，稍等一下"
                        b.tvPipeline.visibility = View.VISIBLE
                    }
                    failed != null -> {
                        b.tvPipeline.text = "电脑${failed.label}没成功，稍后会自动重试"
                        b.tvPipeline.visibility = View.VISIBLE
                        return@launch
                    }
                    sawRunning -> {
                        // 电脑那边刚干完活：立刻把成品同步下来，
                        // 别让老人自己再下拉一次才知道「我那段已经记进去了」
                        if (_b != null) {
                            b.tvPipeline.text = "电脑做完了，正在把成品同步到手机…"
                            b.tvPipeline.visibility = View.VISIBLE
                        }
                        syncFromPc(quiet = true)
                        if (_b != null) b.tvPipeline.visibility = View.GONE
                        return@launch
                    }
                    else -> {
                        b.tvPipeline.visibility = View.GONE
                        return@launch
                    }
                }
                // 有在跑的才盯着，最多盯 1 分钟就交给下次进页面
                if (attempts >= 12) return@launch
                attempts++
                delay(5000)
            }
        }
    }

    /**
     * 跟电脑对一次：把所有**成品**重新拉一遍并落到手机上。
     *
     * 🔴 架构前提（2026-11-26 用户明确）：
     *   工作全在电脑上做（上传落盘 → 云端/本机 whisper 转写 → LLM 整理成事件 → 成文），
     *   手机只做两件事：录 + 展示。所以手机上留的每一份都必须是「成品」，
     *   而且成品必须和电脑一致 —— 这里就是那次对齐动作。
     *
     * 拉的是成品，不是中间产物：事件（含 topic/story）、录音状态、人物、图谱、统计。
     * 每个接口成功后 Api 内部会自己落盘，这里只负责「触发」和「失败不打断」。
     *
     * @param quiet true 时不弹 toast（进页面/后台轮询用）
     * @return 成功同步了几类
     */
    private suspend fun syncFromPc(quiet: Boolean): Int {
        // 用 context 而不是 requireContext()：这个函数也可能从 application 级协程
        // 调进来（等电脑转写完成时），那时 Fragment 可能已经脱离 Activity
        val ctx = context ?: return 0
        if (!Config.isConfigured(ctx)) return 0
        val api = Api(ctx)
        var ok = 0
        if (api.timeline(includePending = true, limit = 300, sort = "recent").isSuccess) ok++
        if (api.recordings().isSuccess) ok++
        if (api.people().isSuccess) ok++
        if (api.graph().isSuccess) ok++
        if (api.stats().isSuccess) ok++
        if (_b == null) return ok

        // 同步完直接把界面换成新的，不等用户再操作
        loadRecentEvents()
        loadRecordings()
        refreshStats()
        refreshDrafts()
        if (!quiet) {
            toast(
                if (ok >= 4) "已经跟电脑对好了"
                else "只对上了一部分（$ok 项），网络好一点再试"
            )
        }
        AppLog.i("RecordFragment", "跟电脑同步成品：成功 $ok 项")
        return ok
    }

    /**
     * 传完之后自动盯着电脑，转写完成后把成品拉回来。
     *
     * 🔴 为什么必须有这一步（2026-11-26 用户原话）：
     *   「转写是电脑收到录音之后，自动会直接完成的」——不需要人判断。
     *
     * 🔴 分工（2026-11-26 用户明确）：
     *   转写 = 纯 ASR，电脑自动做，不需要人动手；
     *   整理 = 手动按「↻ 更新记忆」才做，转写完不自动更新数据库。
     *   所以这里盯到"转写完成"为止，完成后提示按按钮整理。
     *
     * 放在 application 级协程里：中途切到微信、锁屏，回来照样能看到结果。
     */
    private fun awaitPcSettled() {
        if (!isAdded || _b == null) return
        val ctx = requireContext().applicationContext
        if (!Config.isConfigured(ctx)) return
        App.instance.uploadScope.launch {
            var waited = 0
            var sawWork = false
            while (waited < 600) {              // 最多盯 10 分钟（30 分钟录音转写要几分钟）
                delay(5000)
                waited += 5
                val jobs = Api(ctx).jobs(limit = 10).getOrNull().orEmpty()
                if (jobs.any { it.isRunning }) {
                    sawWork = true
                    continue
                }
                if (sawWork) {
                    // 电脑刚干完（转写）：把成品拉回来，录音状态/列表刷新
                    syncFromPc(quiet = true)
                    // A13：切到别的应用时也能知道转写好了（系统通知）
                    Notify.show(
                        ctx, Notify.ID_DONE, Notify.CH_EVENT,
                        "录音转写好了",
                        "点这里打开忆述，按「更新记忆」整理成事。",
                        Notify.mainIntent(ctx)
                    )
                    withContext(Dispatchers.Main) {
                        if (_b == null) return@withContext
                        b.tvPipeline.visibility = View.GONE
                        refreshPipeline()
                        // 🔴 转写=纯 ASR，整理是手动「↻ 更新记忆」——这里不能说"已经出现在最近讲过的事"
                        toast("电脑转写好了，点「↻ 更新记忆」整理成事")
                    }
                    return@launch
                }
                // 一直没见到任务在跑：可能是 worker 还没捡起来（自愈 60 秒一轮）
                if (waited >= 90) {
                    withContext(Dispatchers.Main) {
                        if (_b == null) return@withContext
                        b.tvPipeline.text = "上一段还在电脑上排队，转写完会提示你"
                        b.tvPipeline.visibility = View.VISIBLE
                    }
                    return@launch
                }
            }
        }
    }

    // ── 首页视觉：问候语 + 最近讲过的事 + 录音记录 ──────────────
    /** 顶部问候语：「晚上好，」+ 用户名（未登录显示「你」） */
    private fun renderGreeting() {
        if (_b == null) return
        val raw = Config.user(requireContext()).trim()
        // 按时段问好（原来写死「晚上好」，早上打开也说晚上好）。
        // 与鸿蒙端 readPage 的同一套分档保持一致：<6 夜深 / <12 早上 / <18 下午 / 其余晚上。
        val hour = Calendar.getInstance().get(Calendar.HOUR_OF_DAY)
        val greet = when {
            hour < 6 -> "夜深了"
            hour < 12 -> "早上好"
            hour < 18 -> "下午好"
            else -> "晚上好"
        }
        b.tvGreeting.text = "$greet，" + raw.ifBlank { "你" }
        // 右上角头像：之前只有圆形底、里面什么都没有，看起来就是个黑圈；
        // 现在登录后显示用户名首字，未登录显示「忆」，点它进设置。
        b.tvAvatar.text = if (raw.isBlank()) "忆" else raw.take(1).uppercase()
    }

    /**
     * 最近讲过的事：与「图谱」页共用同一份数据（sort=recent），按讲的先后倒序。
     *
     * 2026-11-26 用户要求：「记录页的事件和图谱页是相通的，这个要优先显示」。
     * 所以这里不再是两张写死的卡，而是真列表：先亮手机上那份，联网再换新的。
     */
    private fun loadRecentEvents() {
        if (_b == null || !isAdded) return
        val api = Api(requireContext())

        val cached = api.timelineRecentCached()
        if (!cached.isNullOrEmpty()) {
            renderRecentEvents(cached.sortedByRecentlyTold(), api.timelineRecentCachedAt())
        }

        if (!Config.isConfigured(requireContext())) {
            // 未登录 + 没缓存：标题下面不能是一片空白，给一句解释（对齐鸿蒙端同一句）
            if (cached.isNullOrEmpty()) renderRecentEvents(emptyList(), 0L)
            return
        }
        viewLifecycleOwner.lifecycleScope.launch {
            api.timeline(includePending = true, limit = 300, sort = "recent").onSuccess { list ->
                if (_b == null || !isAdded) return@onSuccess
                renderRecentEvents(list.sortedByRecentlyTold(), 0L)
            }.onFailure {
                // 断网：什么都不做——有缓存就已经显示上面那份了，别用错误文案盖掉内容
                if (_b == null) return@onFailure
                if (cached.isNullOrEmpty()) {
                    b.llRecentEvents.removeAllViews()
                    b.tvRecentEmpty.visibility = View.VISIBLE
                    b.tvRecentEmpty.text = "暂时连不上服务器。联网后这里会显示您最近讲的事。"
                }
            }
        }
    }

    private fun renderRecentEvents(list: List<MemoirEvent>, cachedAt: Long) {
        if (_b == null) return
        allRecentEvents = list
        b.llRecentEvents.removeAllViews()
        if (list.isEmpty()) {
            b.llRecentBody.visibility = View.GONE
            b.tvRecentHint.visibility = View.GONE
            b.btnFoldRecent.visibility = View.GONE
            return
        }
        val expanded = foldRecent?.expanded == true
        b.btnFoldRecent.visibility = View.VISIBLE
        b.btnFoldRecent.text = if (expanded) "▴ 收起" else "▾ 展开（${list.size} 条）"
        b.llRecentBody.visibility = if (expanded) View.VISIBLE else View.GONE
        b.tvRecentEmpty.visibility = View.GONE
        if (cachedAt > 0L) {
            b.tvRecentHint.visibility = View.VISIBLE
            b.tvRecentHint.text = "本机留存 · ${LocalCache.ago(cachedAt)}，联网会自动更新"
        } else {
            b.tvRecentHint.visibility = View.GONE
        }
        // 展开只列最近 3 条（和上方采访内容重复的细节收掉，完整列表去「查看全部」）
        list.take(3).forEach { ev ->
            b.llRecentEvents.addView(inflateEventRow(ev))
        }
    }

    private fun inflateEventRow(ev: MemoirEvent): View {
        val row = ItemEventRowBinding.inflate(layoutInflater, b.llRecentEvents, false)
        row.tvEvCategory.text = ev.category
        row.tvEvSummary.text = ev.summary.ifBlank { ev.content }.ifBlank { "（这条还没写摘要）" }

        // 这段往事还有几条，这里不写条数：本页只取最近 5 条，
        // 数出来必然是错的，宁可只说「属于哪一段」，条数留给图谱页去数。
        if (ev.hasStory) {
            row.tvEvStory.visibility = View.VISIBLE
            row.tvEvStory.text = "这段往事「${ev.storyTitle}」"
        } else {
            row.tvEvStory.visibility = View.GONE
        }

        // 「讲的」和「事发生的」要分得清：上面是讲的时间（🔴 用录音文件名的时间，
        // 即后端 recorded_at，不是整理入库的 created_at），下面补一句故事里的年代。
        val story = ev.timeLabel.ifBlank { ev.yearStart?.let { "${it}年" }.orEmpty() }
        val toldAt = ev.recordedAt ?: ev.createdAt   // 老后端兜底；两者都空才退回故事时间
        if (toldAt.isNullOrBlank()) {
            row.tvEvTime.text = story.ifBlank { "还没标时间" }
            row.tvEvStoryTime.visibility = View.GONE
            row.tvEvTag.visibility = View.GONE
        } else {
            row.tvEvTime.text = toldLabel(toldAt)
            if (story.isBlank()) {
                row.tvEvStoryTime.visibility = View.GONE
            } else {
                row.tvEvStoryTime.visibility = View.VISIBLE
                row.tvEvStoryTime.text = "故事发生在 $story"
            }
            row.tvEvTag.visibility = if (isJustTold(toldAt)) View.VISIBLE else View.GONE
            row.tvEvPending.visibility = if (ev.isPending) View.VISIBLE else View.GONE
        }
        // 🔴 2026-11-28 owner 改口径：列表行不再挂「纠错」，点开＝看详情，
        // 纠错/确认/作废都在详情弹层里（与记忆页共用一套）。
        row.root.setOnClickListener { showRecentEvent(ev) }
        return row.root
    }

    /** 最近讲过的事：点开看全文/原话；详情里给「确认 / 纠错 / 作废」 */
    private fun showRecentEvent(ev: MemoirEvent) {
        if (!isAdded) return
        val ctx = requireContext()
        val api = Api(ctx)
        val cached = api.eventDetailCached(ev.id)
        fun present(full: MemoirEvent, fromCache: Boolean) {
            if (!isAdded) return
            com.yishu.memoir.memory.EventDetailDialog.show(
                ctx, viewLifecycleOwner.lifecycleScope, full, fromCache
            ) { loadRecentEvents() }
        }
        if (cached != null) present(cached, true)
        viewLifecycleOwner.lifecycleScope.launch {
            api.eventDetail(ev.id).onSuccess { full ->
                if (!isAdded) return@onSuccess
                present(full, false)
            }
        }
    }

    /**
     * 录音记录：7 天内的，最多 10 段；每段写清传没传上去、转出多少字。
     * 7 天内一条都没有时退回最近 3 段，并标明是 7 天前的 —— 别显示成空白。
     */
    private fun loadRecordings() {
        if (_b == null || !isAdded) return
        val api = Api(requireContext())

        api.recordingsCached()?.let { list ->
            allRecordings = list
            renderRecordings(list, api.recordingsCachedAt())
            renderStats()
        }

        if (!Config.isConfigured(requireContext())) return
        viewLifecycleOwner.lifecycleScope.launch {
            api.recordings(limit = 300).onSuccess { list ->
                if (_b == null || !isAdded) return@onSuccess
                allRecordings = list
                renderRecordings(list, 0L)
                renderStats()
            }.onFailure {
                if (_b == null) return@onFailure
                if (api.recordingsCached().isNullOrEmpty()) {
                    b.llRecordings.removeAllViews()
                    b.tvRecEmpty.visibility = View.VISIBLE
                    b.tvRecEmpty.text = "暂时连不上服务器。已经录好的都在手机上，联网后会列在这里。"
                    b.tvRecRange.text = ""
                }
            }
        }
    }

    private fun renderRecordings(all: List<RecordingBrief>, cachedAt: Long) {
        if (_b == null) return
        allRecList = all
        // 7 天内的优先；折叠时默认只显示 3 行，点「展开全部」给全部
        val in7 = all.filter { withinDays(it.recordedAt, 7) }
        val ordered = if (in7.isNotEmpty()) in7 else all
        val show = foldRec?.take(ordered) ?: ordered.take(3)
        b.llRecordings.removeAllViews()
        updateUpToDate(ordered)
        if (show.isEmpty()) {
            b.tvRecEmpty.visibility = View.VISIBLE
            b.tvRecRange.text = ""
            b.btnFoldRec.visibility = View.GONE
            return
        }
        b.tvRecEmpty.visibility = View.GONE
        b.btnFoldRec.visibility = View.VISIBLE
        foldRec?.refresh(ordered.size)
        b.tvRecRange.text = buildString {
            append(if (in7.isNotEmpty()) "显示 ${show.size}/${ordered.size} 段 · 7 天内"
                   else "显示 ${show.size}/${ordered.size} 段（都在 7 天前）")
            if (cachedAt > 0L) append(" · 本机留存")
        }
        show.forEach { b.llRecordings.addView(inflateRecordingRow(it)) }
    }

    /**
     * 一句话说清「手机和电脑对不对得上」（2026-11-28 owner 要求）。
     *
     * 上传是纯异步的：录完就不用管，也不该等。但人需要一眼确认
     * 「最后那段是不是安全到了电脑、转写完了没有」，所以这里给一条状态线：
     *   全部转写完 → ✓ 已是最新
     *   还有排队转写 → 说清几段、给个大致时长预期
     *   有传失败的 → 红字提醒，点那一段可以重试
     */
    private fun updateUpToDate(ordered: List<RecordingBrief>) {
        val r0 = ordered.firstOrNull()
        if (r0 == null) {
            b.tvUpToDate.visibility = View.GONE
            return
        }
        val pending = ordered.count { it.isPendingAsr }
        val failed = ordered.count { it.isFailed }
        val when_ = r0.recordedAt.replace("T", " ").take(16)
        b.tvUpToDate.visibility = View.VISIBLE
        when {
            failed > 0 -> {
                b.tvUpToDate.text = "⚠ 有 $failed 段没传上去——点那一段可以重传，不影响其它段"
                b.tvUpToDate.setTextColor(ContextCompat.getColor(requireContext(), R.color.warm_red))
            }
            pending > 0 -> {
                b.tvUpToDate.text = "电脑上还有 $pending 段在转写（一般十分钟内）。" +
                    "不用等，也不用重说——录完就可以放下去做别的"
                b.tvUpToDate.setTextColor(ContextCompat.getColor(requireContext(), R.color.warning))
            }
            else -> {
                b.tvUpToDate.text = "✓ 已是最新：$when_ 那段已经传上去、也转写完了"
                b.tvUpToDate.setTextColor(ContextCompat.getColor(requireContext(), R.color.success))
            }
        }
    }

    private fun inflateRecordingRow(r: RecordingBrief): View {
        val row = ItemRecordingRowBinding.inflate(layoutInflater, b.llRecordings, false)
        val color = when {
            r.isFailed -> R.color.warm_red
            r.isPendingAsr -> R.color.warning
            else -> R.color.success
        }
        row.dotRecording.background = GradientDrawable().apply {
            shape = GradientDrawable.OVAL
            setColor(ContextCompat.getColor(requireContext(), color))
        }
        row.tvRecWhen.text = "${formatDraftTime(r.recordedAt)} · ${humanDuration(r.durationSec)}"
        val meta = ArrayList<String>()
        meta.add(r.statusLabel)
        if (r.chars > 0) meta.add("${r.chars} 字")
        meta.add(r.sourceLabel)
        row.tvRecMeta.text = meta.joinToString(" · ")
        row.tvRecMeta.setTextColor(
            ContextCompat.getColor(
                requireContext(),
                if (r.isFailed) R.color.warm_red else R.color.text_secondary
            )
        )
        return row.root
    }

    private fun humanDuration(sec: Int): String = when {
        sec <= 0 -> "时长未知"
        sec < 60 -> "$sec 秒"
        sec % 60 == 0 -> "${sec / 60} 分钟"
        else -> "${sec / 60} 分${sec % 60} 秒"
    }

    /** iso 时间 → 「今天 14:20」/「昨天 09:12」/「11.23 20:10」；解析不了就不显示 */
    private fun toldLabel(iso: String?): String {
        if (iso.isNullOrBlank()) return "时间未知"
        return try {
            val date = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).parse(iso.take(19))
                ?: return "刚讲的"
            val now = Calendar.getInstance()
            val then = Calendar.getInstance().apply { time = date }
            val sameYear = now.get(Calendar.YEAR) == then.get(Calendar.YEAR)
            val dayDiff = now.get(Calendar.DAY_OF_YEAR) - then.get(Calendar.DAY_OF_YEAR)
            when {
                sameYear && dayDiff == 0 -> "今天 " + SimpleDateFormat("HH:mm", Locale.US).format(date) + " 讲的"
                sameYear && dayDiff == 1 -> "昨天 " + SimpleDateFormat("HH:mm", Locale.US).format(date) + " 讲的"
                else -> SimpleDateFormat("MM.dd HH:mm", Locale.US).format(date) + " 讲的"
            }
        } catch (_: Exception) {
            "刚讲的"
        }
    }

    /** 24 小时内整理的，标一个「刚讲的」——老人刚说完就想看见它出现 */
    private fun isJustTold(iso: String?): Boolean {
        if (iso.isNullOrBlank()) return false
        return try {
            val date = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).parse(iso.take(19))
                ?: return false
            System.currentTimeMillis() - date.time < 24L * 3600 * 1000
        } catch (_: Exception) {
            false
        }
    }

    /** 后端 isoformat 前 10 位就是日期；只比日期，不比时分 */
    private fun withinDays(iso: String, days: Int): Boolean {
        if (iso.length < 10) return false
        val fmt = SimpleDateFormat("yyyy-MM-dd", Locale.US)
        return try {
            val then = fmt.parse(iso.take(10)) ?: return false
            val from = Calendar.getInstance().apply {
                add(Calendar.DAY_OF_YEAR, -(days - 1))
                set(Calendar.HOUR_OF_DAY, 0); set(Calendar.MINUTE, 0)
                set(Calendar.SECOND, 0); set(Calendar.MILLISECOND, 0)
            }
            !then.before(from.time)
        } catch (_: Exception) {
            false
        }
    }

    // ── 设置入口：连点标题 7 次（老人不会误触）────────────────
    private fun onTitleTap() {
        val now = System.currentTimeMillis()
        if (now - lastTapAt > 1500) titleTaps = 0
        lastTapAt = now
        titleTaps++
        if (titleTaps >= 7) {
            titleTaps = 0
            startActivity(Intent(requireContext(), SettingsActivity::class.java))
        } else if (titleTaps >= 5) {
            toast("再点 ${7 - titleTaps} 次进入设置")
        }
    }

    // ── 本地录音列表适配器（上传状态表）────────
    private inner class DraftAdapter : RecyclerView.Adapter<DraftVH>() {
        private var items: List<UploadQueue.DraftView> = emptyList()

        fun submit(list: List<UploadQueue.DraftView>) {
            items = list
            notifyDataSetChanged()
        }

        override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): DraftVH {
            val binding = ItemDraftBinding.inflate(
                LayoutInflater.from(parent.context), parent, false
            )
            return DraftVH(binding)
        }

        override fun onBindViewHolder(holder: DraftVH, position: Int) = holder.bind(items[position])

        override fun getItemCount(): Int = items.size
    }

    private inner class DraftVH(private val row: ItemDraftBinding) : RecyclerView.ViewHolder(row.root) {
        fun bind(v: UploadQueue.DraftView) {
            val d = v.draft
            val (label, colorRes) = when (v.state) {
                UploadQueue.STATE_UPLOADING -> "传到电脑中…" to R.color.warm_primary
                UploadQueue.STATE_UPLOADED -> "已在电脑上 · 可回放" to R.color.success
                UploadQueue.STATE_WAIT_PC -> "太大 · 插 USB 让电脑取" to R.color.warm_primary
                UploadQueue.STATE_FAILED -> "没传上去：${v.reason.ifBlank { "未知原因" }}" to R.color.warm_red
                else -> "还没传" to R.color.warning
            }
            val color = ContextCompat.getColor(requireContext(), colorRes)
            // 用 OVAL drawable 而不是 setBackgroundColor：后者会把 9dp 圆点画成方块
            row.dotState.background = GradientDrawable().apply {
                shape = GradientDrawable.OVAL
                setColor(color)
            }
            row.tvDraftState.text = label
            row.tvDraftState.setTextColor(color)
            row.tvDraftTime.text = "${formatDraftTime(d.recordedAt)} · ${UploadQueue.durationLabel(d)}"

            // 「太大等电脑取」的那几段也给一个重试：他要是真想硬传，别拦着，
            // 只是默认不再自己去撞墙。
            row.btnRetry.visibility = if (v.state == UploadQueue.STATE_FAILED ||
                v.state == UploadQueue.STATE_PENDING ||
                v.state == UploadQueue.STATE_WAIT_PC) View.VISIBLE else View.GONE
            row.btnRetry.setOnClickListener {
                if (!Config.isConfigured(requireContext())) {
                    toast("还没设置上传凭证")
                    return@setOnClickListener
                }
                App.instance.uploadScope.launch {
                    val r = UploadQueue.retryOne(requireContext(), d)
                    withContext(Dispatchers.Main) {
                        toast(if (r.isSuccess) "已传到电脑" else "没传上去：${r.exceptionOrNull()?.message ?: "未知原因"}")
                        refreshDrafts()
                        refreshPendingCard()
                        refreshStats()
                    }
                }
            }
            row.btnPlay.setOnClickListener { playWav(d.wav) }
            // 存手机：把这段原始录音写到手机「下载/录音」，插数据线直接拷走。
            // 隧道慢到传不动的时候，这是唯一不等网络的出路（2026-12-06 owner 要求）。
            row.btnExport.setOnClickListener { exportDraft(d) }
        }
    }

    /** 把某段草稿原样导出到手机「下载/录音」目录 */
    private fun exportDraft(d: UploadQueue.Draft) {
        val appCtx = requireContext().applicationContext
        val stamp = d.recordedAt.replace(Regex("[^0-9]"), "").take(12)
        val name = LocalSaver.safeName("忆述录音_${stamp}_${UploadQueue.durationLabel(d)}.wav")
        toast("正在存到手机…")
        viewLifecycleOwner.lifecycleScope.launch {
            val r = withContext(Dispatchers.IO) {
                LocalSaver.saveFile(appCtx, d.wav, name, mime = "audio/wav")
            }
            r.fold(
                onSuccess = { path ->
                    AppLog.i("RecordFragment", "导出成功 $path | ${d.wav.length()}B")
                    toast("已存到手机「$path」，插数据线就能拷到电脑")
                },
                onFailure = { e ->
                    AppLog.e("RecordFragment", "导出失败：${e.message}", e)
                    toast("没存上：${e.message ?: "未知原因"}")
                },
            )
        }
    }

    /** 回放：同一时刻只放一段，换段先释放上一段 */
    private fun playWav(file: File) {
        if (!file.exists()) {
            toast("录音文件不在了")
            return
        }
        currentPlayer?.release()
        currentPlayer = null
        currentPlayer = try {
            MediaPlayer().apply {
                setDataSource(file.absolutePath)
                setOnCompletionListener { mp ->
                    mp.release()
                    if (currentPlayer === mp) currentPlayer = null
                }
                prepare()
                start()
            }
        } catch (e: Exception) {
            toast("播放失败：${e.message ?: "未知错误"}")
            null
        }
    }

    private fun formatDraftTime(iso: String): String {
        return try {
            val date: Date = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).parse(iso)
                ?: return "刚才"
            val now = Calendar.getInstance()
            val then = Calendar.getInstance().apply { time = date }
            if (now.get(Calendar.YEAR) == then.get(Calendar.YEAR) &&
                now.get(Calendar.DAY_OF_YEAR) == then.get(Calendar.DAY_OF_YEAR)
            ) {
                SimpleDateFormat("今天 HH:mm", Locale.US).format(date)
            } else {
                SimpleDateFormat("MM.dd HH:mm", Locale.US).format(date)
            }
        } catch (_: Exception) {
            "刚才"
        }
    }


    // ══════════ 采访引导（2026-12-17）══════════════════════════
    private fun scrollSubtitlesTo(top: Boolean) {
        if (_b == null) return
        b.scrollSubtitles.post {
            if (_b == null) return@post
            b.scrollSubtitles.fullScroll(if (top) View.FOCUS_UP else View.FOCUS_DOWN)
        }
    }

    private fun renderMute() {
        if (_b == null) return
        b.btnMute.text = if (muted) "🔇 已静音" else "🔊 有声"
    }

    private fun toggleMute() {
        muted = !muted
        prefs.edit().putBoolean("interview_muted", muted).apply()
        renderMute()
        if (state == State.IDLE && (ttsPlayer != null || guidanceWaiting)) {
            val p = guidancePurpose
            stopSpeaking()
            if (p == "confirm") {
                b.rowConfirm.visibility = View.VISIBLE
                b.rowInterrupt.visibility = View.GONE
                guidanceWaiting = false
                b.tvInterviewStatus.visibility = View.VISIBLE
                b.tvInterviewStatus.text = "这个话题讲完了吗？"
            } else if (p.isNotBlank()) {
                guidanceWaiting = true
                b.rowInterrupt.visibility = View.VISIBLE
                b.btnInterrupt.visibility = View.GONE
                b.btnStartWhenMuted.visibility = View.VISIBLE
                b.tvInterviewStatus.visibility = View.VISIBLE
                b.tvInterviewStatus.text = "已静音 · 看完文字点「看完了，开始说」"
            }
        }
    }

    private fun renderInterviewPlaceholder() {
        if (_b == null) return
        b.tvInterviewTopic.text = "采访"
        b.tvReporterText.text = "点下方「采访引导」，忆述陪您慢慢聊；也可以点旁边「直接录」，想说什么就说什么。"
        b.tvAlternatives.visibility = View.GONE
        b.tvInterviewStatus.visibility = View.GONE
    }

    private fun renderInterviewSession(s: InterviewSession) {
        if (_b == null) return
        interview = s
        b.tvInterviewTopic.text = s.current?.title?.ifBlank { "采访" } ?: "采访"
        val alts = s.alternatives.map { it.title }.filter { it.isNotBlank() }
        if (alts.isNotEmpty()) {
            b.tvAlternatives.visibility = View.VISIBLE
            b.tvAlternatives.text = "备选话题：" + alts.joinToString(" · ")
        } else {
            b.tvAlternatives.visibility = View.GONE
        }
        if (state == State.IDLE && ttsPlayer == null && !guidanceWaiting &&
            b.rowConfirm.visibility != View.VISIBLE && guidancePurpose.isBlank()) {
            val q = s.current?.question.orEmpty()
            reporterPlainText = (s.opening.ifBlank { "忆述陪您慢慢聊。" } + "\n" + q).trim()
            b.tvReporterText.text = reporterPlainText
            val lastUser = s.history.lastOrNull { it.role == "user" }?.text.orEmpty()
            if (lastUser.isNotBlank()) {
                b.boxReply.visibility = View.VISIBLE
                b.tvReplyText.text = lastUser
            }
            scrollSubtitlesTo(top = true)
        }
    }

    private fun loadInterviewSession() {
        if (_b == null) return
        if (!Config.isConfigured(requireContext())) {
            renderInterviewPlaceholder()
            return
        }
        val appCtx = requireContext().applicationContext
        val cached = Api(appCtx).interviewSessionCached()
        if (cached != null) renderInterviewSession(cached)
        else if (interview == null) renderInterviewPlaceholder()
        if (interviewLoading) return
        interviewLoading = true
        viewLifecycleOwner.lifecycleScope.launch {
            Api(appCtx).interviewSession().onSuccess { s ->
                if (_b != null) renderInterviewSession(s)
            }.onFailure {
                if (_b != null && interview == null) renderInterviewPlaceholder()
            }
            interviewLoading = false
        }
    }

    private fun currentSpeakText(): String {
        val s = interview ?: return ""
        val cur = s.current
        return s.speakText.ifBlank {
            (s.opening + "\n" + (cur?.question.orEmpty())).trim()
        }
    }

    private fun playCurrentGuidance() {
        if (state != State.IDLE) return
        stopSpeaking()
        guidancePurpose = "start"
        val s = interview
        if (s != null) {
            speakFor("start", currentSpeakText())
            return
        }
        val appCtx = requireContext().applicationContext
        b.tvInterviewStatus.visibility = View.VISIBLE
        b.tvInterviewStatus.text = "记者正在准备…"
        viewLifecycleOwner.lifecycleScope.launch {
            Api(appCtx).interviewSession().onSuccess { ns ->
                if (_b == null) return@onSuccess
                renderInterviewSession(ns)
                speakFor("start", currentSpeakText())
            }.onFailure {
                if (_b == null) return@onFailure
                renderInterviewPlaceholder()
                toast("暂时连不上电脑，先用「直接录」也可以")
            }
        }
    }

    private fun replayCurrentGuidance() {
        if (state != State.IDLE) return
        if (guidanceWaiting) return
        val p = guidancePurpose.ifBlank { "start" }
        val text = reporterPlainText.ifBlank { currentSpeakText() }
        if (text.isBlank()) return
        if (p == "confirm") {
            b.rowConfirm.visibility = View.GONE
            speakFor("confirm", text)
        } else {
            speakFor("start", text)
        }
    }

    private fun interruptGuidance() {
        if (guidancePurpose == "confirm") return
        stopSpeaking()
        guidanceWaiting = false
        beepThenRecord()
    }

    private fun continueAfterGuidance() {
        if (!guidanceWaiting) return
        guidanceWaiting = false
        beepThenRecord()
    }

    private fun beepThenRecord() {
        if (_b == null) return
        guidanceWaiting = false
        b.rowInterrupt.visibility = View.GONE
        b.rowConfirm.visibility = View.GONE
        b.tvInterviewStatus.visibility = View.VISIBLE
        b.tvInterviewStatus.text = "滴声后请开始说…"
        Tone.beep(requireContext().applicationContext, 220) {
            if (_b == null) return@beep
            pendingKind = "interview"
            if (state == State.IDLE) beginRecording()
        }
    }

    private var speechSeq = 0

    private fun showReporterPlain(text: String) {
        reporterPlainText = text
        if (_b != null) {
            b.tvReporterText.text = text
            scrollSubtitlesTo(top = true)
        }
    }

    private fun stopSpeaking() {
        speechSeq++
        highlightRunnable?.let { highlightHandler.removeCallbacks(it) }
        highlightRunnable = null
        highlightSegments = emptyList()
        try { ttsPlayer?.stop() } catch (_: Exception) {}
        try { ttsPlayer?.release() } catch (_: Exception) {}
        ttsPlayer = null
        ttsFile?.delete()
        ttsFile = null
        if (_b != null) {
            b.rowInterrupt.visibility = View.GONE
            if (reporterPlainText.isNotBlank()) b.tvReporterText.text = reporterPlainText
        }
    }

    private fun speakFor(purpose: String, text: String) {
        if (_b == null) return
        guidancePurpose = purpose
        guidanceWaiting = false
        stopSpeaking()
        reporterPlainText = text
        showReporterPlain(text)
        b.tvInterviewStatus.visibility = View.VISIBLE
        b.tvInterviewStatus.text = if (muted) "已静音 · 看文字" else "记者正在说…"
        if (purpose == "confirm") {
            b.rowInterrupt.visibility = View.GONE
        } else {
            b.rowInterrupt.visibility = View.VISIBLE
            b.btnInterrupt.visibility = View.VISIBLE
            b.btnStartWhenMuted.visibility = View.GONE
        }
        if (muted) {
            waitAfterGuidance(purpose)
            return
        }
        if (!Config.isConfigured(requireContext())) {
            waitAfterGuidance(purpose)
            return
        }
        val seq = ++speechSeq
        val appCtx = requireContext().applicationContext
        viewLifecycleOwner.lifecycleScope.launch {
            Api(appCtx).interviewTts(text).onSuccess { tts ->
                if (seq != speechSeq || _b == null) return@onSuccess
                if (!tts.ok || tts.audio.isBlank()) {
                    waitAfterGuidance(purpose)
                    return@onSuccess
                }
                playTts(tts, purpose)
            }.onFailure {
                if (seq != speechSeq || _b == null) return@onFailure
                waitAfterGuidance(purpose)
            }
        }
    }

    private fun waitAfterGuidance(purpose: String) {
        if (_b == null) return
        if (purpose == "confirm") {
            b.rowInterrupt.visibility = View.GONE
            b.rowConfirm.visibility = View.VISIBLE
            b.btnFinishToday.visibility = View.VISIBLE
            guidanceWaiting = false
            b.tvInterviewStatus.visibility = View.VISIBLE
            b.tvInterviewStatus.text = "这个话题讲完了吗？"
        } else {
            guidanceWaiting = true
            b.rowInterrupt.visibility = View.VISIBLE
            b.btnInterrupt.visibility = View.GONE
            b.btnStartWhenMuted.visibility = View.VISIBLE
            b.tvInterviewStatus.visibility = View.VISIBLE
            b.tvInterviewStatus.text = if (muted) "已静音 · 看完文字点「看完了，开始说」"
            else "语音暂时不可用 · 看完文字点「看完了，开始说」"
        }
    }

    private fun playTts(tts: InterviewTts, purpose: String) {
        if (_b == null) return
        try {
            val bytes = Base64.decode(tts.audio, Base64.DEFAULT)
            val f = File(requireContext().cacheDir, "interview_tts_${System.currentTimeMillis()}.wav")
            f.writeBytes(bytes)
            ttsFile?.delete()
            ttsFile = f
            try { ttsPlayer?.release() } catch (_: Exception) {}
            val mp = MediaPlayer()
            mp.setDataSource(f.absolutePath)
            mp.setOnCompletionListener { player ->
                try { player.release() } catch (_: Exception) {}
                if (ttsPlayer === player) {
                    ttsPlayer = null
                    stopHighlight()
                    if (_b != null) b.tvReporterText.text = reporterPlainText
                    finishGuidance(purpose)
                }
            }
            mp.setOnErrorListener { player, _, _ ->
                try { player.release() } catch (_: Exception) {}
                if (ttsPlayer === player) {
                    ttsPlayer = null
                    stopHighlight()
                    waitAfterGuidance(purpose)
                }
                true
            }
            mp.prepare()
            ttsPlayer = mp
            b.tvInterviewStatus.visibility = View.VISIBLE
            b.tvInterviewStatus.text = "记者正在说，可随时打断"
            mp.start()
            startHighlight(tts.segments)
        } catch (e: Exception) {
            AppLog.w("RecordFragment", "记者语音播放失败：${e.message}")
            waitAfterGuidance(purpose)
        }
    }

    private fun finishGuidance(purpose: String) {
        if (_b == null) return
        if (purpose == "confirm") {
            b.rowInterrupt.visibility = View.GONE
            b.rowConfirm.visibility = View.VISIBLE
            b.btnFinishToday.visibility = View.VISIBLE
            b.tvInterviewStatus.visibility = View.VISIBLE
            b.tvInterviewStatus.text = "这个话题讲完了吗？"
        } else {
            beepThenRecord()
        }
    }

    private fun startHighlight(segments: List<TtsSegment>) {
        stopHighlight()
        if (segments.isEmpty() || _b == null) return
        highlightSegments = segments
        highlightStartedAt = System.currentTimeMillis()
        val r = object : Runnable {
            override fun run() {
                if (_b == null) return
                val pos = System.currentTimeMillis() - highlightStartedAt
                renderHighlight(pos)
                if (highlightRunnable === this) {
                    highlightHandler.postDelayed(this, 120)
                }
            }
        }
        highlightRunnable = r
        highlightHandler.post(r)
    }

    private fun stopHighlight() {
        highlightRunnable?.let { highlightHandler.removeCallbacks(it) }
        highlightRunnable = null
    }

    private fun renderHighlight(posMs: Long) {
        if (_b == null) return
        val segs = highlightSegments
        if (segs.isEmpty()) {
            b.tvReporterText.text = reporterPlainText
            return
        }
        val full = segs.joinToString("") { it.text }
        val sb = SpannableString(full)
        var start = 0
        var active = -1
        segs.forEachIndexed { idx, seg ->
            if (posMs >= seg.startMs && posMs < seg.endMs) active = idx
        }
        if (active < 0) active = segs.indexOfLast { posMs >= it.endMs }
        val ctx = context ?: return
        val activeColor = ContextCompat.getColor(ctx, R.color.warm_primary)
        val pastColor = ContextCompat.getColor(ctx, R.color.text_secondary)
        val futureColor = ContextCompat.getColor(ctx, R.color.text_primary)
        segs.forEachIndexed { idx, seg ->
            val end = (start + seg.text.length).coerceAtMost(full.length)
            if (end > start) {
                sb.setSpan(ForegroundColorSpan(if (idx == active) activeColor else if (idx < active) pastColor else futureColor),
                    start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
                if (idx == active) {
                    sb.setSpan(StyleSpan(Typeface.BOLD), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
                }
            }
            start = end
        }
        b.tvReporterText.text = sb
    }

    private fun showConfirmFlow() {
        if (_b == null) return
        val confirmText = interview?.confirmText?.ifBlank { null }
            ?: "这个话题您讲完了吗？讲完了我就问下一个；还想补充就接着来。"
        b.boxReply.visibility = if (liveReplyText.isBlank()) View.GONE else View.VISIBLE
        if (liveReplyText.isNotBlank()) b.tvReplyText.text = liveReplyText
        speakFor("confirm", confirmText)
    }

    private fun onTopicDone() {
        if (_b == null) return
        stopSpeaking()
        b.rowConfirm.visibility = View.GONE
        b.rowInterrupt.visibility = View.GONE
        guidanceWaiting = false
        b.tvInterviewStatus.visibility = View.VISIBLE
        b.tvInterviewStatus.text = "正在准备下一个话题…"
        val appCtx = requireContext().applicationContext
        val topicId = interview?.current?.id
        viewLifecycleOwner.lifecycleScope.launch {
            Api(appCtx).interviewDone(topicId).onSuccess { s ->
                if (_b == null) return@onSuccess
                guidancePurpose = ""
                renderInterviewSession(s)
                speakFor("next", s.nextSpeak.ifBlank { currentSpeakText() })
            }.onFailure {
                if (_b == null) return@onFailure
                toast("暂时连不上电脑，稍后再试")
                renderInterviewSession(interview ?: return@onFailure)
            }
        }
    }

    private fun onTopicKeep() {
        if (_b == null) return
        stopSpeaking()
        b.rowConfirm.visibility = View.GONE
        b.rowInterrupt.visibility = View.GONE
        guidanceWaiting = false
        b.tvInterviewStatus.visibility = View.VISIBLE
        b.tvInterviewStatus.text = "好，接着刚才的话题说…"
        val appCtx = requireContext().applicationContext
        viewLifecycleOwner.lifecycleScope.launch {
            Api(appCtx).interviewKeep().onSuccess { s ->
                if (_b == null) return@onSuccess
                guidancePurpose = ""
                renderInterviewSession(s)
                speakFor("next", s.nextSpeak.ifBlank { currentSpeakText() })
            }.onFailure {
                if (_b == null) return@onFailure
                val q = interview?.current?.question.orEmpty()
                speakFor("next", "好，那咱们还接着刚才这个话题说。$q")
            }
        }
    }

    private fun onFinishToday() {
        if (_b == null) return
        stopSpeaking()
        guidanceWaiting = false
        guidancePurpose = ""
        b.rowConfirm.visibility = View.GONE
        b.rowInterrupt.visibility = View.GONE
        b.btnStartWhenMuted.visibility = View.GONE
        b.tvInterviewStatus.visibility = View.VISIBLE
        b.tvInterviewStatus.text = "今天先到这儿，下次打开还从「上次讲到哪」接着说。"
        val s = interview
        if (s != null) {
            val q = s.current?.question.orEmpty()
            reporterPlainText = (s.opening + "\n" + q).trim()
            b.tvReporterText.text = reporterPlainText
        }
    }

    private fun togglePause() {
        if (state != State.RECORDING) return
        paused = !paused
        recorder.setPaused(paused)
        if (paused) {
            pauseStartedAt = System.currentTimeMillis()
            b.btnManual.text = "继续"
            b.tvVad.visibility = View.VISIBLE
            b.tvVad.text = "已暂停 · 点「继续」接着说"
            b.tvVad.setTextColor(ContextCompat.getColor(requireContext(), R.color.text_secondary))
            b.tvInterviewStatus.visibility = View.VISIBLE
            b.tvInterviewStatus.text = "已暂停，接着说时点「继续」"
        } else {
            if (pauseStartedAt > 0L) pausedTotalMs += System.currentTimeMillis() - pauseStartedAt
            pauseStartedAt = 0L
            b.btnManual.text = "暂停"
            b.tvInterviewStatus.visibility = View.VISIBLE
            b.tvInterviewStatus.text = "正在听您说…"
        }
    }

    private fun startCaptionLoop() {
        captionJob?.cancel()
        val appCtx = requireContext().applicationContext
        captionJob = viewLifecycleOwner.lifecycleScope.launch {
            while (isActive) {
                delay(4500)
                if (state != State.RECORDING || recordingKind != "interview" || paused) continue
                val wav = currentWav ?: continue
                if (captionInFlight) continue
                val data = recorder.currentDataBytes()
                if (data - captionCursor < 16000L) continue
                val from = captionCursor
                val to = data
                captionCursor = to
                val chunk = buildWavChunk(wav, from, to) ?: continue
                captionInFlight = true
                val res = Api(appCtx).interviewAsr(chunk)
                captionInFlight = false
                res.onSuccess { r ->
                    if (_b != null && r.text.isNotBlank()) appendLiveReply(r.text)
                }
            }
        }
    }

    private fun appendLiveReply(text: String) {
        val t = text.trim()
        if (t.isBlank() || _b == null) return
        liveReplyText = if (liveReplyText.isBlank()) t else liveReplyText + t
        b.boxReply.visibility = View.VISIBLE
        b.tvReplyText.text = liveReplyText
        scrollSubtitlesTo(top = false)
    }

    private fun flushFinalCaption(wav: File, dataBytes: Long) {
        val appCtx = requireContext().applicationContext
        val from = captionCursor
        val chunk = if (dataBytes - from >= 8000L) buildWavChunk(wav, from, dataBytes) else null
        captionCursor = dataBytes
        viewLifecycleOwner.lifecycleScope.launch {
            var finalText = liveReplyText
            if (chunk != null && !captionInFlight) {
                captionInFlight = true
                Api(appCtx).interviewAsr(chunk).onSuccess { r ->
                    if (r.text.isNotBlank()) {
                        appendLiveReply(r.text)
                        finalText = liveReplyText
                    }
                }
                captionInFlight = false
            }
            if (finalText.isNotBlank()) {
                Api(appCtx).interviewDialogue("user", finalText)
            }
        }
    }

    /** 从正在写的 WAV 里取 [fromPcm,toPcm) 裸 PCM，补 44 字节 WAV 头用于在线快转 */
    private fun buildWavChunk(wav: File, fromPcm: Long, toPcm: Long): ByteArray? {
        return try {
            val len = (toPcm - fromPcm).toInt()
            if (len <= 0) return null
            val raf = RandomAccessFile(wav, "r")
            val body = ByteArray(len)
            try {
                raf.seek(44L + fromPcm)
                val avail = (raf.length() - (44L + fromPcm)).coerceAtLeast(0L).toInt()
                val n = minOf(len, avail)
                if (n <= 0) return null
                raf.readFully(body, 0, n)
                if (n < len) return wavHeader(n) + body.copyOf(n)
            } finally {
                raf.close()
            }
            wavHeader(len) + body
        } catch (e: Exception) {
            null
        }
    }

    private fun wavHeader(dataLen: Int): ByteArray {
        val sr = 16000; val ch = 1; val bps = 16; val byteRate = sr * ch * bps / 8
        val h = java.nio.ByteBuffer.allocate(44).order(java.nio.ByteOrder.LITTLE_ENDIAN)
        h.put("RIFF".toByteArray(Charsets.US_ASCII))
        h.putInt(36 + dataLen)
        h.put("WAVE".toByteArray(Charsets.US_ASCII))
        h.put("fmt ".toByteArray(Charsets.US_ASCII))
        h.putInt(16); h.putShort(1); h.putShort(ch.toShort()); h.putInt(sr)
        h.putInt(byteRate); h.putShort((ch * bps / 8).toShort()); h.putShort(bps.toShort())
        h.put("data".toByteArray(Charsets.US_ASCII)); h.putInt(dataLen)
        return h.array()
    }

    private fun toast(msg: String) {
        if (isAdded) Toast.makeText(requireContext(), msg, Toast.LENGTH_SHORT).show()
    }
}
