package com.yishu.memoir.net

/**
 * 后端返回结构（对齐 modules/ai/memoir 的实现）。
 * 解析统一走 org.json，不引序列化插件。
 */

data class AppBrief(
    val id: String,
    val appName: String,
    val userName: String,
    val pairId: Int,
    val llmLane: String,
)

data class Usage(
    val recordings: Int = 0,
    val events: Int = 0,
    val people: Int = 0,
)

data class Profile(
    val app: AppBrief?,
    val usage: Usage,
    val llmEnabled: Boolean,
)

data class MemoirEvent(
    val id: String,
    val timeLabel: String,
    /** 方案 B 的展示时间（结构字段拼出来的，不读「约」后缀）；老数据等于 timeLabel */
    val timeDisplay: String = "",
    /** 方案 C 的事件类型：episode（那一次的事）/ habit（常这样）/ setting（那时候就是那样） */
    val kind: String = "episode",
    val yearStart: Int?,
    val summary: String,
    val content: String,
    val originalQuote: String,
    val people: List<String> = emptyList(),
    /** 地点名（后端按 place_id 关联后回填） */
    val place: String = "",
    /** pending（机器抽出来待确认）/ confirmed / conflict / archived（作废，移出成文素材） */
    val status: String = "confirmed",
    val emotion: String = "",
    val chapter: String = "",
    /** 主题（闭集 8 类：家与亲人/上学读书/工作谋生/玩的事情/吃穿住行/身体病痛/时代变化/其他）
     *  chapter 说「人生哪个阶段」，topic 说「这件事属于哪种生活」——两个维度不互相替代 */
    val topic: String = "",
    /** 同一条口述里被拆成几条的同一段往事，共享一个 storyId；单条事件没有 story */
    val storyId: String = "",
    val storyTitle: String = "",
    /** 同一段往事的其他几条（只有展开详情时才带，列表不查） */
    val storySiblings: List<StorySibling> = emptyList(),
    /** 🔴 录入时间 = 用户讲这段话的时刻（= 录音文件名里的时间，如 r_20261125_063556）。
     *  2026-11-27 后端从关联录音 recorded_at 返回。列表显示/「最近讲的」排序必须优先用它；
     *  created_at 是 LLM 整理入库时刻（UTC，晚几小时），不是录入时间。 */
    val recordedAt: String? = null,
    /** 整理入库时间（UTC）——只留作兼容老后端兜底，不用于显示"讲的时间" */
    val createdAt: String? = null,
    val updatedAt: String? = null,
) {
    /** 待确认：老人需要点一下「对，就是这样」 */
    val isPending: Boolean get() = status == "pending"
    val isArchived: Boolean get() = status == "archived"

    /** 类别：优先主题，老数据没有 topic 才退回人生阶段 —— 图谱页按它分组 */
    val category: String get() = topic.ifBlank { chapter.ifBlank { "其他" } }

    /** 有没有挂在一段「故事线」上（多条串一起才显示） */
    val hasStory: Boolean get() = storyTitle.isNotBlank()
}

/** 主题闭集的固定顺序（与后端 memoir/topics.py 的 TOPICS 一一对应）。
 *  筛选条按这个顺序排，老人每次看到的位置都一样，不会找不到。 */
val TOPIC_ORDER = listOf(
    "家与亲人", "上学读书", "工作谋生", "玩的事情",
    "吃穿住行", "身体病痛", "时代变化", "其他",
)

/** 事件类型（方案 C 的 kind）固定顺序：一件事 / 常这样 / 那时候就是。
 *  用户 2026-11-28 要求「事件分类更细致一点，按 Episode 列」——
 *  这三个就是抽取时就分好的，不用再让模型猜。 */
val KIND_ORDER = listOf("episode", "habit", "setting")

fun kindLabel(kind: String): String = when (kind) {
    "habit" -> "常这样"
    "setting" -> "那时候就是那样"
    else -> "那一件事"
}

/** 同一段往事里的另一条。点开一条时列出来，避免「信息串不完整」。 */
data class StorySibling(
    val id: String,
    val summary: String,
    val timeLabel: String = "",
)

/** 事件纠错的可改字段（与后端 EventPatch 一一对应）。
 *  2026-11-28 owner 要求「名词、事实、时间、地点、人物都要能改」——
 *  事实=summary，时间=time_label，人物=people（逗号分隔），地点=place_name。 */
enum class EventField(val key: String, val label: String, val multiline: Boolean) {
    SUMMARY("summary", "这件事是什么（改人名、地名等名词也在这里）", false),
    CONTENT("content", "这件事的经过（正文，讲得完整一些）", true),
    TIME_LABEL("time_label", "时间（比如「1978 年春天」）", false),
    PEOPLE("people", "涉及人物（多个人用顿号隔开，如「父亲、老王」）", false),
    PLACE("place_name", "地点（留空不动；填「无」清掉）", false),
    ORIGINAL_QUOTE("original_quote", "您当时是怎么说的", true),
    EMOTION("emotion", "当时的心情", false),
    CHAPTER("chapter", "属于哪一段人生", false),
}

/**
 * 名词纠错·影响预览（2026-11-28）。
 *
 * owner：「人名叫错了要能一次改全，名词纠错对所有事件都适用」——
 * 所以先让后端数一遍这个词砸在多少条事件、是不是某个人名/地名，再动手。
 */
data class TermHit(
    val old: String = "",
    val events: Int = 0,
    val people: List<String> = emptyList(),
    val places: List<String> = emptyList(),
    val samples: List<String> = emptyList(),
) {
    val nothingToDo: Boolean get() = events == 0 && people.isEmpty() && places.isEmpty()
}

/** 名词纠错·执行结果 */
data class TermResult(
    val events: Int = 0,
    val peopleRenamed: Int = 0,
    val peopleMerged: Int = 0,
    val placesRenamed: Int = 0,
    val placesMerged: Int = 0,
) {
    fun summary(): String = buildString {
        if (events > 0) append("改了 $events 条事件")
        if (peopleRenamed > 0) { if (isNotEmpty()) append("；"); append("$peopleRenamed 个人名") }
        if (peopleMerged > 0) { if (isNotEmpty()) append("；"); append("合并 $peopleMerged 个重名人物") }
        if (placesRenamed > 0) { if (isNotEmpty()) append("；"); append("$placesRenamed 个地名") }
        if (placesMerged > 0) { if (isNotEmpty()) append("；"); append("合并 $placesMerged 个重名地点") }
        if (isEmpty()) append("没有找到要改的地方")
    }
}

/**
 * 回忆录页顶部状态（2026-11-28 用户要求）：
 *   最后一次录音是什么时候 / 最后一次文学回忆录是什么时候 /
 *   这两个时间之间又录了多少字 —— 用来判断「要不要再更新一版」。
 */
data class DocStatus(
    val lastRecordingAt: String? = null,
    /** 还有几段录音在转写（>0 说明电脑还在跑 ASR） */
    val asrPending: Int = 0,
    /** 最后一次事件提取（入库）的时刻 */
    val lastExtractAt: String? = null,
    val lastDocAt: String? = null,
    val lastDocTitle: String = "",
    val lastDocVersion: Int = 0,
    val lastDocWordCount: Int = 0,
    /** 录音口径：成文后又录了多少字（记录页统计用） */
    val charsSinceDoc: Int = 0,
    val recordingsSinceDoc: Int = 0,
    /** 事件口径：成文后又抽了多少件事 / 多少字（回忆录页主展示） */
    val eventsSinceDoc: Int = 0,
    val eventCharsSinceDoc: Int = 0,
) {
    /** 成文之后又抽出了新事件 → 值得提示「可以更新一版」 */
    val hasNewMaterial: Boolean get() = eventsSinceDoc > 0 || charsSinceDoc > 0
}

/** 后端处理任务（抽取事件、成文、文笔蒸馏…） */
data class JobBrief(
    val id: String,
    val jobType: String,
    val status: String,
    val progress: Int,
    val error: String,
    val createdAt: String,
    // 成文任务完成后后端回填的 token 用量，如「DeepSeek 原生/deepseek-flash · 3,214 token（入 2,501 / 出 713）」
    val tokenLabel: String = "",
) {
    // 后端状态取值：queued / running / done / failed / canceled（见 memoir/worker.py）
    val isRunning: Boolean get() = status == "running" || status == "queued"
    val isFailed: Boolean get() = status == "failed"

    /**
     * 老人看得懂的任务名。
     *
     * 只写动作、不写主体 —— 因为调用方会拼「电脑正在${label}」。
     * 别再写「转写录音」当成一句话直接显示，那样没有主语，人在手机上会
     * 误以为手机在转写（转写其实全在 PC 服务里跑）。
     */
    val label: String
        get() = when (jobType) {
            "asr" -> "转写录音"
            "extract" -> "整理成事件"
            "compose" -> "写这一章"
            "compose_book" -> "写整本"
            "outline_book" -> "按结构写自传"
            "style" -> "学您的说话风格"
            "full_assemble" -> "合成全书"
            else -> "处理"
        }
}

/** 一条已上传的录音（记录页「录音记录」+ 统计都用它） */
data class RecordingBrief(
    val id: String,
    val durationSec: Int,
    val recordedAt: String,
    /** asr_pending / transcribed / extracted / reviewed / failed / duplicate */
    val status: String = "",
    val chars: Int = 0,
    /** manual / interview / watch */
    val sourceType: String = "",
) {
    val isPendingAsr: Boolean get() = status == "asr_pending"
    val isFailed: Boolean get() = status == "failed"
    /** 重复上传被自动折叠的副本：不算段数、不算分钟、不重复展示 */
    val isDuplicate: Boolean get() = status.equals("duplicate", ignoreCase = true)

    /**
     * 老人看得懂的状态，配一个颜色资源。
     *
     * 🔴 文案必须带主语「电脑」：转写、整理、成文全在 PC 服务里跑，
     * 手机只负责上传原始录音和展示成品。原来只写「正在转写…」，
     * 人在手机上看就会以为是手机在干活 —— 这是 2026-11-26 用户亲自提出的误解。
     */
    val statusLabel: String
        get() = when (status) {
            "asr_pending" -> "已在电脑上排队转写…"
            "transcribed" -> "电脑转写好了"
            "extracted" -> "已整理成事"
            "reviewed" -> "已整理 · 已核对"
            "failed" -> "电脑转写失败，稍后自动重试"
            // 同一段因为回执丢失被传了多次时，电脑会自动只转一条，其余标成这个
            "duplicate" -> "同一段重复上传 · 已合并"
            "" -> "已传到电脑"
            else -> status
        }

    val sourceLabel: String
        get() = when (sourceType) {
            "watch" -> "手表"
            "interview" -> "访谈"
            else -> "手机"
        }
}

data class TextUpload(
    val recordingId: String,
    val chars: Int,
    val note: String,
)

/** 数据同步中心：电脑端全量摘要（一次接口拿全，供和手机缓存对比） */
data class SyncDocBrief(
    val id: String, val title: String, val version: Int,
    val wordCount: Int, val createdAt: String?, val docType: String,
)

data class SyncSummary(
    val eventsTotal: Int, val eventsConfirmed: Int, val eventsPending: Int,
    val latestRecordedAt: String?,
    val docsTotal: Int, val docs: List<SyncDocBrief>,
    val graphPeople: Int, val graphEdges: Int, val graphEvents: Int,
    val people: Int, val recordings: Int,
    val serverTime: String?,
)

data class Person(
    val id: String,
    val name: String,
    val relation: String,
    val background: String,
    val firstSeenYear: Int?,
    val eventCount: Int = 0,
)

data class GraphNode(
    val id: String,
    val name: String,
    val relation: String,
    val firstSeenYear: Int?,
    /** 出现的事件数，决定节点大小 */
    val eventCount: Int = 0,
    /** 中心节点「我」 */
    val ego: Boolean = false,
    /** 出现的人生阶段，决定颜色 */
    val chapters: List<String> = emptyList(),
)

data class GraphEdge(
    val source: String,
    val target: String,
    val weight: Int,
)

data class MemoirGraph(
    val nodes: List<GraphNode> = emptyList(),
    val edges: List<GraphEdge> = emptyList(),
    val events: Int = 0,
    val yearMin: Int? = null,
    val yearMax: Int? = null,
)

/** 文学回忆录的一章（或全本） */
/** 一版正文的段落目录：后端按正文确定性生成，手机优先用它，没网时用本机缓存那份 */
data class DocOutlineItem(
    val index: Int,
    val title: String,
    val offset: Int = 0,
    val chars: Int = 0,
    /** 2=章 3=节 4=更小；老缓存没有这个字段，当章算 */
    val level: Int = 2,
)

data class MemoirDoc(
    val id: String,
    val title: String,
    val version: Int,
    val wordCount: Int,
    val createdAt: String?,
    val content: String = "",
    val outline: List<DocOutlineItem> = emptyList(),
)

/** 关系图谱的一次定格：每版带日期，可回看、可存到手机 */
data class GraphSnapshot(
    val id: String,
    val version: Int,
    val docId: String? = null,
    val nodeCount: Int = 0,
    val edgeCount: Int = 0,
    val eventCount: Int = 0,
    val note: String = "",
    val createdAt: String? = null,
    val graph: MemoirGraph? = null,
    /** 后端原始图谱 JSON，存到手机时原样写文件，不丢字段 */
    val rawJson: String = "",
)

/** 盘点的「一件事」：已讲或未讲完共用 */
data class CoverageEvent(
    val id: String,
    val summary: String,
    val timeLabel: String,
    val chapter: String,
)

/** 盘点的一组：某章/某年代下的一组事件 */
data class CoverageGroup(
    val key: String,
    val title: String,
    val count: Int,
    val events: List<CoverageEvent>,
)

/** 空白年代：该补录什么 */
data class BlankYear(
    val key: String,
    val title: String,
    val hint: String,
)

/** APP 主动触发的「已讲/没讲完/还空着」盘点清单 */
data class Coverage(
    val spokenCount: Int,
    val unfinishedCount: Int,
    val blankCount: Int,
    val headline: String,
    val spoken: List<CoverageGroup>,
    val unfinished: List<CoverageEvent>,
    val blankYears: List<BlankYear>,
    val promiseWords: String,
    val openThreads: List<String>,
    val refreshTriggered: Int = 0,
)

/** 自传结构里的一节（后端叫 piece，界面上叫「节」） */
data class OutlinePiece(
    val id: String,
    var title: String,
    val eventIds: List<String>,
    var wordCount: Int,
    val note: String,
    /** 这一节属于哪个话题（家与亲人/上学读书/玩的事情…），给树上那行小标签用 */
    var topic: String = "",
)

/** 自传结构里的一章 */
data class OutlineChapter(
    val id: String,
    /** 章名可改（2026-11-28：结构树要能自己组织，不能只能改篇名） */
    var title: String,
    val groupKey: String,
    val pieces: MutableList<OutlinePiece>,
) {
    /** 这一章收了多少件事 */
    fun eventCount(): Int = pieces.sumOf { it.eventIds.size }
    /** 按顺序铺开这一章的事件 id */
    fun eventIds(): List<String> = pieces.flatMap { it.eventIds }
}

/** 可编辑的自传结构（几章几篇、每篇收录哪些事） */
data class Outline(
    val title: String,
    val chapters: MutableList<OutlineChapter>,
    val chapterCount: Int = 0,
    val pieceCount: Int = 0,
    val eventCount: Int = 0,
    val hint: String = "",
    /** 排法：topic=按话题整理 / recorded=按语音录入顺序（2026-12-01 新增选项） */
    val order: String = "topic",
) {
    /** 扁平展开所有篇，供逐篇回看 */
    fun allPieces(): List<Pair<String, OutlinePiece>> =
        chapters.flatMap { ch -> ch.pieces.map { ch.title to it } }
}

/** 已保存的一版结构（带版本与状态） */
data class OutlineVersion(
    val id: String,
    val version: Int,
    val title: String,
    val status: String,
    val outline: Outline?,
    val note: String,
    val createdAt: String?,
)

data class UploadResult(
    val recordingId: String,
    val chars: Int,
    val asrEngine: String?,
    val note: String?,
)

/**
 * 边录边传的单段回执（2026-12-06）。
 *
 * 和 [UploadResult] 分开：传中间段时服务端**不会**给 recording_id（整段还没完），
 * 硬套 UploadResult 会让「HTTP 200 但没有记录号=假成功」那条铁律误报。
 */
data class SegmentAck(
    val index: Int,
    /** 服务端已把整段拼好入库（只有 final=true 才可能） */
    val done: Boolean,
    val recordingId: String?,
    val chars: Int,
    val note: String?,
)

/**
 * 「上次讲到哪」— 口述连续性上下文。
 * 后端从最近一条转写稿末尾提取，不编造；has_last=false 时 APP 不显示卡片。
 */
data class Continuation(
    val hasLast: Boolean,
    val last: LastRecord?,
    val openThreads: List<String>,
    val pendingEvents: List<PendingThread>,
    val recentEvents: List<RecentEvent> = emptyList(),
    val hint: String,
) {
    /** 有东西可显示就显示卡片（只有事件、没有转写稿时也算） */
    val hasAnything: Boolean get() = hasLast || recentEvents.isNotEmpty()

    data class LastRecord(
        val id: String,
        val recordedAt: String,
        val timeLabel: String,
        val duration: Int,
        val chars: Int,
        val lastWords: String,
    )

    /** 最近记录下来的事件（首页列的就是它，不再贴转写原文） */
    data class RecentEvent(
        val id: String,
        val summary: String,
        val timeLabel: String,
        val chapter: String,
        val pending: Boolean,
    )

    data class PendingThread(
        val id: String,
        val summary: String,
        val timeLabel: String,
        val chapter: String,
    )
}

/**
 * 按「最近讲的」倒序。
 *
 * 后端 sort=recent 已按「录音时间 recorded_at」倒序；这里再排一次是为了两件事：
 * ① 老版本后端没有这个参数时（返回的是年正序），至少反过来先看最近的年代；
 * ② 优先按录入时间（录音），老后端没有就退回 created_at，再没有就年正序反转。
 */
/** 按「事发生的年份」从早到晚排（一生时间线）；没有年份的排最后，不丢。 */
fun List<MemoirEvent>.sortedByHappened(): List<MemoirEvent> =
    sortedWith(
        compareBy<MemoirEvent> { it.yearStart ?: Int.MAX_VALUE }
            .thenBy { it.yearStart?.let { _ -> it.timeDisplay } ?: "" }
    )

fun List<MemoirEvent>.sortedByRecentlyTold(): List<MemoirEvent> =
    if (any { !it.recordedAt.isNullOrBlank() }) {
        sortedByDescending { it.recordedAt ?: it.createdAt.orEmpty() }
    } else if (any { !it.createdAt.isNullOrBlank() }) {
        sortedByDescending { it.createdAt.orEmpty() }
    } else reversed()


// ── 采访引导（传记记者 · 2026-12-17）────────────────────────────────────
data class InterviewTopic(
    val id: String,
    val title: String,
    val question: String,
    val hint: String,
    val reason: String,
    val status: String = "active",
)

data class InterviewLine(val role: String, val text: String, val at: String = "")

data class InterviewSession(
    val pairId: Int,
    val displayName: String,
    val firstTime: Boolean,
    val opening: String,
    val speakText: String,
    val confirmText: String,
    val current: InterviewTopic?,
    val alternatives: List<InterviewTopic>,
    val doneTitles: List<String>,
    val history: List<InterviewLine>,
    val updatedAt: String = "",
    val nextSpeak: String = "",
)

data class TtsSegment(val text: String, val startMs: Long, val endMs: Long)

data class InterviewTts(
    val ok: Boolean,
    val audio: String,
    val mime: String,
    val durationMs: Int,
    val segments: List<TtsSegment>,
    val cached: Boolean = false,
    val error: String = "",
)

data class InterviewAsr(
    val text: String,
    val error: String = "",
    val elapsedMs: Int = 0,
)
