package com.yishu.memoir.memory

import android.app.AlertDialog
import com.yishu.memoir.util.FontScale
import android.content.Intent
import android.os.Bundle
import android.view.View
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.core.content.ContextCompat
import androidx.fragment.app.Fragment
import androidx.lifecycle.lifecycleScope
import com.yishu.memoir.Config
import com.yishu.memoir.R
import com.yishu.memoir.databinding.FragmentGraphBinding
import com.yishu.memoir.databinding.ItemEventRowBinding
import com.yishu.memoir.net.Api
import com.yishu.memoir.net.GraphSnapshot
import com.yishu.memoir.net.MemoirEvent
import com.yishu.memoir.net.MemoirGraph
import com.yishu.memoir.net.KIND_ORDER
import com.yishu.memoir.net.TOPIC_ORDER
import com.yishu.memoir.net.kindLabel
import com.yishu.memoir.net.sortedByHappened
import com.yishu.memoir.net.sortedByRecentlyTold
import com.yishu.memoir.util.Feedback
import com.yishu.memoir.util.LocalCache
import com.yishu.memoir.util.LocalSaver
import com.yishu.memoir.util.PageSettings
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 记忆图谱：**事件是核心，人物关系是其次**（2026-11-26 按用户要求重构）。
 *
 * 用户原话：「图谱的核心是事件（学校生活，日常，游戏，。。。），人物图谱是其次。
 * 事件显示要倒序，重点是最近讲的（离现在最近的事）。」
 *
 * 所以默认视图换成「事件」：
 *   - 主题筛选（全部 / 家与亲人 / 上学读书 / 玩的事情…，闭集固定顺序，只出有数据的）
 *   - 每件事一行，按**最近讲的**倒序（后端 sort=recent，按 created_at 倒序）
 *   - 点一行看全文与原话（正文留在手机上，断网也能看）
 * 人物关系图整体退到第二个视图，需要时再点进去看。
 *
 * 离线：事件与人物图都先读手机那份（v1.0.2 的 LocalCache），联网回来再更新。
 */
class GraphFragment : Fragment(R.layout.fragment_graph) {

    private var _b: FragmentGraphBinding? = null
    private val b get() = _b!!

    private companion object {
        const val TAB_EVENTS = 0
        const val TAB_PEOPLE = 1
        const val CAT_ALL = "全部"
    }

    private var tab = TAB_EVENTS

    /** 事件视图 */
    private var allEvents: List<MemoirEvent> = emptyList()
    private var category = CAT_ALL
    /** 事件类型筛选：all / episode / habit / setting（方案 C 的 kind） */
    private var kindFilter = "all"
    /** 筛选：false=最近讲的（默认，离现在最近的在前）/ true=按发生时间（从早到晚） */
    private var sortByTime = false
    /**
     * 状态筛选：all / pending。
     * 🔴 2026-11-28 owner：「上一版看不到哪里有待确认的事件」——
     * 待确认必须能一眼筛出来，还能一键都确认。
     */
    private var statusFilter = "all"

    /** 人物视图 */
    private var selected: GraphSnapshot? = null
    private var snapshots: List<GraphSnapshot> = emptyList()

    /** 现在这张图是不是「用本机事件算出来的」（而不是服务端存下来的那张） */
    private var localFromEvents = false

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        super.onViewCreated(view, savedInstanceState)
        FontScale.relax(view)
        _b = FragmentGraphBinding.bind(view)

        b.tabEvents.setOnClickListener { selectTab(TAB_EVENTS) }
        b.tabPeople.setOnClickListener { selectTab(TAB_PEOPLE) }

        b.graphView.onSelect = onSelect@{ name, others ->
            if (!isAdded || _b == null) return@onSelect
            b.tvGraphHint.text = when {
                name == null -> getString(R.string.graph_legend)
                others.isEmpty() -> "「$name」还没有和别人的共同回忆"
                else -> "「$name」常和 " + others.take(4).joinToString("、") + " 在一起"
            }
        }
        b.tvGraphVersion.setOnClickListener { showVersionPicker() }
        b.btnSaveGraph.setOnClickListener { saveCurrent() }

        // 排序切换：最近讲的（找「刚说的」）/ 按发生时间（看一生脉络）
        b.sortRecent.setOnClickListener {
            if (sortByTime) {
                sortByTime = false
                updateSortUi()
                renderEventRows()
            }
        }
        b.sortTime.setOnClickListener {
            if (!sortByTime) {
                sortByTime = true
                updateSortUi()
                renderEventRows()
            }
        }
        updateSortUi()

        // 状态筛选：全部 / 只看待确认
        b.chipStatusAll.setOnClickListener {
            if (statusFilter != "all") {
                statusFilter = "all"
                renderEventRows()
            }
        }
        b.chipStatusPending.setOnClickListener {
            if (statusFilter != "pending") {
                statusFilter = "pending"
                renderEventRows()
            }
        }
        // 逐条确认：一条一条看，对的点确认，错的改一下
        b.cardReview.setOnClickListener {
            startActivity(Intent(requireContext(), ReviewActivity::class.java))
        }

        // 名词纠错：通用功能，放在页面最顶上（owner 11-28）
        b.btnTermFix.setOnClickListener {
            TermFixDialog.show(requireContext(), viewLifecycleOwner.lifecycleScope) { loadEvents() }
        }

        // 读设置页保存的默认视图（右上角齿轮改完立即生效）
        val defaultTab = if (PageSettings.graphDefaultTab(requireContext()) == "people")
            TAB_PEOPLE else TAB_EVENTS
        selectTab(defaultTab)
    }

    override fun onResume() {
        super.onResume()
        if (_b != null) reload()
    }

    /** 供容器切换 Tab 时刷新：只刷当前这个子视图 */
    fun reload() {
        if (!isAdded || _b == null) return
        if (tab == TAB_EVENTS) loadEvents() else loadPeople()
    }

    private fun selectTab(t: Int) {
        if (_b == null) return
        tab = t
        val on = ContextCompat.getColor(requireContext(), R.color.text_on_primary)
        val off = ContextCompat.getColor(requireContext(), R.color.text_secondary)
        val eventsOn = t == TAB_EVENTS
        b.eventGroup.visibility = if (eventsOn) View.VISIBLE else View.GONE
        b.peopleGroup.visibility = if (eventsOn) View.GONE else View.VISIBLE
        b.tabEvents.background =
            if (eventsOn) ContextCompat.getDrawable(requireContext(), R.drawable.bg_tab_active) else null
        b.tabEvents.setTextColor(if (eventsOn) on else off)
        b.tabPeople.background =
            if (eventsOn) null else ContextCompat.getDrawable(requireContext(), R.drawable.bg_tab_active)
        b.tabPeople.setTextColor(if (eventsOn) off else on)

        if (eventsOn) loadEvents() else loadPeople()
    }

    // ── 事件视图（核心） ────────────────────────────────────────
    private fun loadEvents() {
        if (!isAdded || _b == null) return
        val api = Api(requireContext())

        // ① 手机里那份立刻摆出来（不转圈、不等网络）
        val cached = api.timelineRecentCached()
        if (!cached.isNullOrEmpty()) renderEvents(cached.sortedByRecentlyTold(), api.timelineRecentCachedAt())

        if (!Config.isConfigured(requireContext())) {
            if (cached.isNullOrEmpty()) {
                b.tvEvEmpty.text = "还没设置上传凭证，去设置里填一下"
                b.tvEvEmpty.visibility = View.VISIBLE
            }
            return
        }

        // ② 联网更新：sort=recent = 按「最近讲的」倒序
        viewLifecycleOwner.lifecycleScope.launch {
            api.timeline(includePending = true, limit = 300, sort = "recent").onSuccess { list ->
                if (!isAdded || _b == null) return@onSuccess
                renderEvents(list.sortedByRecentlyTold(), 0L)
            }.onFailure { e ->
                if (!isAdded || _b == null) return@onFailure
                if (cached.isNullOrEmpty()) {
                    // 有缓存就一律别盖掉内容；连缓存都没有才解释一句人话
                    b.tvEvEmpty.text = emptyHint(e, "讲过的事")
                    b.tvEvEmpty.visibility = View.VISIBLE
                    b.llEvents.removeAllViews()
                }
            }
        }
    }

    private fun renderEvents(list: List<MemoirEvent>, cachedAt: Long) {
        if (_b == null) return
        allEvents = list
        // 计数与排序说明统一在 renderEventRows() 里写（跟着筛选/排序实时变）
        if (cachedAt > 0L) {
            b.tvEvOffline.visibility = View.VISIBLE
            b.tvEvOffline.text = getString(R.string.offline_only_fmt, LocalCache.ago(cachedAt))
        } else {
            b.tvEvOffline.visibility = View.GONE
        }
        renderCategories()
        renderKinds()
        renderEventRows()
    }

    /** 排序按钮的高亮状态（选中=深底浅字） */
    private fun updateSortUi() {
        if (_b == null) return
        val on = ContextCompat.getColor(requireContext(), R.color.text_on_primary)
        val off = ContextCompat.getColor(requireContext(), R.color.text_secondary)
        val active = ContextCompat.getDrawable(requireContext(), R.drawable.bg_tab_active)
        val idle = ContextCompat.getDrawable(requireContext(), R.drawable.bg_chip)
        b.sortRecent.background = if (sortByTime) idle else active
        b.sortRecent.setTextColor(if (sortByTime) off else on)
        b.sortTime.background = if (sortByTime) active else idle
        b.sortTime.setTextColor(if (sortByTime) on else off)
    }

    /**
     * 事件类型筛选条：全部 + 数据里真实出现过的 kind。
     * kind 是抽取时判好的（那一次 / 常这样 / 那时候就是那样），
     * 比 topic 更细一层：topic 说「哪方面的生活」，kind 说「这件事是什么形态」。
     */
    private fun renderKinds() {
        if (_b == null) return
        b.llKinds.removeAllViews()
        b.llKinds.addView(makeKindChip("all", "全部 ${allEvents.size}"))
        KIND_ORDER.forEach { k ->
            val n = allEvents.count { it.kind == k }
            if (n > 0) b.llKinds.addView(makeKindChip(k, "${kindLabel(k)} $n"))
        }
        if (kindFilter != "all" && allEvents.none { it.kind == kindFilter }) kindFilter = "all"
    }

    private fun makeKindChip(key: String, label: String): View {
        val dv = resources.displayMetrics.density
        val selected = key == kindFilter
        return TextView(requireContext()).apply {
            text = label
            textSize = 13f
            gravity = android.view.Gravity.CENTER
            minHeight = (48 * dv).toInt()
            setTextColor(
                ContextCompat.getColor(
                    requireContext(),
                    if (selected) R.color.text_on_primary else R.color.text_secondary
                )
            )
            background = ContextCompat.getDrawable(
                requireContext(),
                if (selected) R.drawable.bg_tab_active else R.drawable.bg_chip
            )
            setPadding((14 * dv).toInt(), 0, (14 * dv).toInt(), 0)
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { marginEnd = (8 * dv).toInt() }
            setOnClickListener {
                if (kindFilter != key) {
                    kindFilter = key
                    renderKinds()
                    renderEventRows()
                }
            }
        }
    }

    /**
     * 主题筛选条：全部 + 数据里真实出现过的主题，按**固定 8 类顺序**排。
     *
     * 为什么不用「按最近讲的类别在前」：老人每次进来看到的顺序都在变，
     * 上次在第 3 个位置的「玩的事情」这次跑到第 6 个，找不到就干脆不点了。
     * 固定顺序（家与亲人→上学读书→…→其他）从第一次用就一样，形成肌肉记忆。
     * 老数据没有 topic（只有 chapter）时，类别退回 chapter，排在固定类之后。
     */
    private fun renderCategories() {
        if (_b == null) return
        val present = allEvents.map { it.category }.toSet()

        val cats = ArrayList<String>()
        cats.add(CAT_ALL)
        TOPIC_ORDER.forEach { if (it in present) cats.add(it) }
        // 固定 8 类之外还有值（老数据按人生阶段分的），排最后，不丢
        present.forEach { if (!cats.contains(it)) cats.add(it) }
        if (!cats.contains(category)) category = CAT_ALL

        b.llCats.removeAllViews()
        cats.forEach { name ->
            val n = if (name == CAT_ALL) allEvents.size else allEvents.count { it.category == name }
            b.llCats.addView(makeChip(if (name == CAT_ALL) name else "$name $n"))
        }
    }

    /** chip 上带条数，改名后点击要按原名筛（条数是显示用的） */
    private fun makeChip(label: String): View {
        val dv = resources.displayMetrics.density
        val bare = label.substringBefore(" ").trim()
        val selected = bare == category
        return TextView(requireContext()).apply {
            text = label
            textSize = 13f
            gravity = android.view.Gravity.CENTER
            minHeight = (48 * dv).toInt()
            setTextColor(
                ContextCompat.getColor(
                    requireContext(),
                    if (selected) R.color.text_on_primary else R.color.text_secondary
                )
            )
            background = ContextCompat.getDrawable(
                requireContext(),
                if (selected) R.drawable.bg_tab_active else R.drawable.bg_chip
            )
            setPadding((14 * dv).toInt(), 0, (14 * dv).toInt(), 0)
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { marginEnd = (8 * dv).toInt() }
            setOnClickListener {
                if (category != bare) {
                    category = bare
                    renderCategories()
                    renderEventRows()
                }
            }
        }
    }

    private fun renderEventRows() {
        if (_b == null) return
        // 三个筛选叠加：主题 × 类型 × 状态（待确认）
        var list = if (category == CAT_ALL) allEvents
        else allEvents.filter { it.category == category }
        if (kindFilter != "all") list = list.filter { it.kind == kindFilter }
        if (statusFilter == "pending") list = list.filter { it.isPending }
        list = if (sortByTime) list.sortedByHappened() else list.sortedByRecentlyTold()

        updateStatusChips()

        b.tvEvCount.text = if (sortByTime) {
            "已经讲清 ${list.size} 件事 · 按发生时间从早到晚排"
        } else {
            "已经讲清 ${list.size} 件事 · 按最近讲的排在前面"
        }

        b.llEvents.removeAllViews()
        if (list.isEmpty()) {
            b.tvEvEmpty.visibility = View.VISIBLE
            b.tvEvEmpty.text = when {
                allEvents.isEmpty() -> getString(R.string.memory_empty_timeline)
                statusFilter == "pending" -> "没有待确认的事了 —— 电脑整理出来的都已经被您确认过"
                else -> {
                    val c = if (category == CAT_ALL) "" else "「$category」"
                    val k = if (kindFilter == "all") "" else "「${kindLabel(kindFilter)}」"
                    "${c}${k}还没有讲过的内容"
                }
            }
            return
        }
        b.tvEvEmpty.visibility = View.GONE
        list.forEach { ev ->
            val row = ItemEventRowBinding.inflate(layoutInflater, b.llEvents, false)
            // kind 不是默认的「那一次」时挂个小标签，一眼看出这条是习惯/状态而不是具体事件
            row.tvEvCategory.text =
                if (ev.kind == "episode") ev.category else "${ev.category} · ${kindLabel(ev.kind)}"
            row.tvEvSummary.text = ev.summary.ifBlank { ev.content }.ifBlank { "（这条还没写摘要）" }

            // 故事线：同一条口述里被拆成几条的同一段往事，告诉他「这段还有 N 条」，
            // 不然点开一条看到一半就断了，会觉得「讲得不完整」。
            val sibCount = if (ev.storyId.isBlank()) 0
            else allEvents.count { it.storyId == ev.storyId } - 1
            if (ev.hasStory && sibCount > 0) {
                row.tvEvStory.visibility = View.VISIBLE
                row.tvEvStory.text = "这段往事「${ev.storyTitle}」还有 $sibCount 条"
            } else {
                row.tvEvStory.visibility = View.GONE
            }

            val story = ev.timeLabel.ifBlank { ev.yearStart?.let { "${it}年" }.orEmpty() }
            // 🔴 讲的时间 = 录音时间（recorded_at），不是整理入库的 created_at
            val toldAt = ev.recordedAt ?: ev.createdAt
            if (toldAt.isNullOrBlank()) {
                // 老版本后端没给「讲的时间」：退回故事里的时间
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
                row.tvEvTag.text = "刚讲的"
            }
            row.tvEvPending.visibility = if (ev.isPending) View.VISIBLE else View.GONE
            row.root.setOnClickListener { showEventDetail(ev) }
            b.llEvents.addView(row.root)
        }
    }

    /** 状态筛选 chip 的外观 + 待确认横幅（逐条确认入口） */
    private fun updateStatusChips() {
        if (_b == null) return
        val pend = allEvents.count { it.isPending }
        val on = ContextCompat.getColor(requireContext(), R.color.text_on_primary)
        val off = ContextCompat.getColor(requireContext(), R.color.text_secondary)
        val activeBg = ContextCompat.getDrawable(requireContext(), R.drawable.bg_tab_active)
        val idleBg = ContextCompat.getDrawable(requireContext(), R.drawable.bg_chip)

        val allOn = statusFilter == "all"
        b.chipStatusAll.background = if (allOn) activeBg else idleBg
        b.chipStatusAll.setTextColor(if (allOn) on else off)
        b.chipStatusPending.background = if (allOn) idleBg else activeBg
        b.chipStatusPending.setTextColor(if (allOn) off else on)
        b.chipStatusPending.text = "待确认 $pend"
        // 有没认的事才摆逐条确认入口
        if (pend > 0) {
            b.cardReview.visibility = View.VISIBLE
            b.tvReviewBannerTitle.text = "还有 $pend 件事等您确认"
        } else {
            b.cardReview.visibility = View.GONE
        }
    }

    /** 点一件事：看全文和当时原话。正文手机上存过就用存的那份 */
    private fun showEventDetail(ev: MemoirEvent) {
        if (!isAdded) return
        val api = Api(requireContext())
        val cached = api.eventDetailCached(ev.id)
        if (cached != null) openDetail(cached, fromCache = true)

        viewLifecycleOwner.lifecycleScope.launch {
            api.eventDetail(ev.id).onSuccess { full ->
                if (!isAdded) return@onSuccess
                if (cached == null) openDetail(full, fromCache = false)
            }
        }
    }

    /**
     * 详情弹层。🔴 owner 11-28：点开 = 看详情，**只有详情里才有纠错按钮**；
     * 确认 / 作废 也在这一层（这就是「事件确认」的落点）。
     */
    private fun openDetail(e: MemoirEvent, fromCache: Boolean) {
        if (!isAdded) return
        EventDetailDialog.show(
            requireContext(),
            viewLifecycleOwner.lifecycleScope,
            e,
            fromCache = fromCache,
        ) { loadEvents() }
    }

    /** iso 时间 → 「今天 14:20 讲的」；解析不了就说「刚讲的」 */
    private fun toldLabel(iso: String?): String {
        if (iso.isNullOrBlank()) return "时间未知"
        return try {
            val date = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).parse(iso.take(19))
                ?: return "刚讲的"
            val now = java.util.Calendar.getInstance()
            val then = java.util.Calendar.getInstance().apply { time = date }
            val sameYear = now.get(java.util.Calendar.YEAR) == then.get(java.util.Calendar.YEAR)
            val dayDiff = now.get(java.util.Calendar.DAY_OF_YEAR) - then.get(java.util.Calendar.DAY_OF_YEAR)
            when {
                sameYear && dayDiff == 0 ->
                    "今天 " + SimpleDateFormat("HH:mm", Locale.US).format(date) + " 讲的"
                sameYear && dayDiff == 1 ->
                    "昨天 " + SimpleDateFormat("HH:mm", Locale.US).format(date) + " 讲的"
                else -> SimpleDateFormat("MM.dd HH:mm", Locale.US).format(date) + " 讲的"
            }
        } catch (_: Exception) {
            "刚讲的"
        }
    }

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

    // ── 人物关系视图（其次） ────────────────────────────────────
    private fun loadPeople() {
        if (!isAdded || _b == null) return
        val api = Api(requireContext())
        val hasCache = showLocalFirst(api)

        if (!Config.isConfigured(requireContext())) {
            if (!hasCache) showEmpty("还没设置上传凭证，去设置里填一下")
            else showOffline(getString(R.string.offline_only_fmt, LocalCache.ago(api.graphCachedAt())), true)
            return
        }

        viewLifecycleOwner.lifecycleScope.launch {
            // 版本清单失败不挡主图
            api.graphSnapshots().onSuccess { snapshots = it }

            val targetId = selected?.id
            if (targetId != null) {
                api.graphSnapshot(targetId).onSuccess { snap ->
                    if (!isAdded || _b == null) return@onSuccess
                    selected = snap
                    updateVersionLabel()
                    val g = snap.graph
                    if (g == null || g.nodes.isEmpty()) {
                        showEmpty("这一版图谱读不出来")
                    } else {
                        render(g)
                        showOffline(null, false)
                    }
                }.onFailure { e ->
                    if (!isAdded || _b == null) return@onFailure
                    val local = api.graphSnapshotCached(targetId)
                    val lg = local?.graph
                    if (lg != null && lg.nodes.isNotEmpty()) {
                        render(lg)
                        showOffline("离线 · 这一版图谱存在手机上，联网后能看到服务端的最新数据", true)
                    } else {
                        showEmpty(emptyHint(e))
                    }
                }
            } else {
                api.graph(minWeight = PageSettings.graphMinWeight(requireContext()), ego = true).onSuccess { g ->
                    if (!isAdded || _b == null) return@onSuccess
                    if (g.nodes.isEmpty()) {
                        showEmpty(getString(R.string.memory_empty_graph))
                    } else {
                        render(g)
                        showOffline(null, false)
                    }
                }.onFailure { e ->
                    if (!isAdded || _b == null) return@onFailure
                    if (hasCache) {
                        showOffline(
                            if (localFromEvents) "现在连不上服务，这张图是用手机上存的事件画的"
                            else getString(R.string.offline_only_fmt, LocalCache.ago(api.graphCachedAt())),
                            true,
                        )
                    } else {
                        showEmpty(emptyHint(e))
                    }
                }
            }
        }
    }

    /**
     * 把手机里存的那一份立刻画出来。
     *
     * 两个来源，按可靠度排：
     *   ① 服务端存下来的那张图（graph_p18.json）—— 最准
     *   ② 用手机里的事件自己算一张 —— 服务端那张从来没有过时也有图看
     * 「一进页面就说服务器出错」是绝不能接受的：这些数据本来就在手机里。
     *
     * @return 是否真的画上了一张图（没存过就 false，交给联网流程处理）
     */
    private fun showLocalFirst(api: Api): Boolean {
        if (_b == null) return false

        // 版本清单也先铺上，断网也能打开「历史版本」看看有哪些版
        api.graphSnapshotsCached()?.let { if (it.isNotEmpty()) snapshots = it }

        val serverAt = api.graphCachedAt()
        localFromEvents = false
        val g: MemoirGraph? = if (selected == null) {
            val fromServer = api.graphCached()?.takeIf { it.nodes.isNotEmpty() }
            if (fromServer != null) {
                fromServer
            } else {
                // 服务端那张没有 → 用本机事件自己算，别让页面空着
                api.localGraph().also { localFromEvents = it != null }
            }
        } else {
            api.graphSnapshotCached(selected!!.id)?.graph
        }
        if (g == null || g.nodes.isEmpty()) return false

        render(g)
        showOffline(
            if (serverAt > 0L) getString(R.string.offline_cache_fmt, LocalCache.ago(serverAt))
            else "现在连不上服务，这张图是用手机上存的事件画的；联网后会自动更新",
            false,
        )
        return true
    }

    /** 本机根本没存过时给的说明 —— 不把 HTTP 错误原文丢给老人看 */
    private fun emptyHint(e: Throwable?, what: String = "这张图"): String {
        val why = e?.message?.takeIf { it.isNotBlank() }
        val head = "手机上还没存下$what。"
        val tail = "等网络好一点，打开这一页一次，它就会留在手机里，以后没网也能看。"
        return if (why == null) "$head$tail" else "$head$tail\n\n（这一次没连上：$why）"
    }

    private fun render(g: MemoirGraph) {
        b.graphView.visibility = View.VISIBLE
        b.tvGraphEmpty.visibility = View.GONE
        b.tvStatEvents.text = g.events.toString()
        b.tvStatPeople.text = g.nodes.count { !it.ego }.toString()
        b.tvStatYears.text = if (g.yearMin != null && g.yearMax != null) {
            String.format(Locale.ROOT, "%02d–%02d", g.yearMin % 100, g.yearMax % 100)
        } else {
            "—"
        }
        b.tvGraphYears.text = if (g.yearMin != null && g.yearMax != null) {
            "${g.yearMin} — ${g.yearMax}"
        } else {
            ""
        }
        b.tvGraphHint.text = getString(R.string.graph_legend)
        b.graphView.setData(g)
    }

    private fun updateVersionLabel() {
        if (_b == null) return
        val s = selected
        b.tvGraphVersion.text = if (s == null) {
            getString(R.string.graph_current)
        } else {
            "第 ${s.version} 版 · ${s.createdAt?.replace("T", " ")?.take(16).orEmpty()}  ▾"
        }
    }

    /** 点标题选版本：当前 / 某一版历史快照 */
    private fun showVersionPicker() {
        if (!isAdded) return
        val ctx = requireContext()
        val labels = ArrayList<String>()
        val ids = ArrayList<String?>()
        labels.add(getString(R.string.graph_current) + "  ▾")
        ids.add(null)
        snapshots.forEach { s ->
            val date = s.createdAt?.replace("T", " ")?.take(16).orEmpty()
            labels.add("第 ${s.version} 版 · $date · ${s.eventCount}件事/${s.nodeCount}人")
            ids.add(s.id)
        }
        AlertDialog.Builder(ctx)
            .setTitle(R.string.graph_history)
            .setItems(labels.toTypedArray()) { _, which ->
                val id = ids.getOrNull(which)
                if (id == null) {
                    selected = null
                    updateVersionLabel()
                    loadPeople()
                } else {
                    val api = Api(ctx)
                    // 先铺手机上存过的那一版，再等网络
                    val cachedSnap = api.graphSnapshotCached(id)
                    val cachedGraph = cachedSnap?.graph
                    if (cachedGraph != null && cachedGraph.nodes.isNotEmpty()) {
                        selected = cachedSnap
                        updateVersionLabel()
                        render(cachedGraph)
                    }
                    viewLifecycleOwner.lifecycleScope.launch {
                        api.graphSnapshot(id).onSuccess { snap ->
                            if (!isAdded || _b == null) return@onSuccess
                            selected = snap
                            updateVersionLabel()
                            val g = snap.graph
                            if (g != null && g.nodes.isNotEmpty()) {
                                render(g)
                                showOffline(null, false)
                            }
                        }.onFailure { e ->
                            if (!isAdded || _b == null) return@onFailure
                            val local = api.graphSnapshotCached(id)
                            val lg = local?.graph
                            if (lg != null && lg.nodes.isNotEmpty()) {
                                selected = local
                                updateVersionLabel()
                                render(lg)
                                showOffline("离线 · 这一版存在手机上", true)
                            } else {
                                toast("读不到这版：${e.message ?: "未知原因"}。这一版要联网打开过一次才会存到手机")
                            }
                        }
                    }
                }
            }
            .show()
    }

    /** 存到手机：看历史版就存那一版；看当前则先定格一版再存；联网失败就存屏幕上这张 */
    private fun saveCurrent() {
        val ctx = requireContext()
        Feedback.busy(ctx, "正在把图谱存到手机…")
        viewLifecycleOwner.lifecycleScope.launch {
            val api = Api(ctx)
            val snap: GraphSnapshot? = when {
                selected != null && !selected!!.rawJson.isBlank() -> selected
                selected != null -> api.graphSnapshot(selected!!.id).getOrNull()
                else -> api.saveGraphSnapshot(note = "手机留存").getOrNull()
            }
            if (snap != null) {
                val name = "记忆图谱_第${snap.version}版_" +
                    LocalSaver.safeName(snap.createdAt?.take(10) ?: "未标日期") + ".txt"
                val result = withContext(Dispatchers.IO) {
                    LocalSaver.saveText(ctx, name, buildText(snap))
                }
                result.onSuccess {
                    Feedback.done(ctx, getString(R.string.graph_saved))
                    loadPeople()
                }.onFailure { e -> Feedback.fail(ctx, e, "没存上：${e.message ?: "未知原因"}") }
                return@launch
            }

            // 联网没成：把屏幕上正在看的那张图直接写到手机上，别让人白点一下
            val onScreen = selected?.graph ?: api.graphCached()
            if (onScreen == null || onScreen.nodes.isEmpty()) {
                Feedback.fail(ctx, msg = "没存成：连不上服务器，手机上也还没存过这张图")
                return@launch
            }
            val stamp = SimpleDateFormat("yyyy-MM-dd_HHmm", Locale.CHINA).format(Date())
            val name = "记忆图谱_本机留存_${LocalSaver.safeName(stamp)}.txt"
            val text = buildTextFromGraph(onScreen)
            val result = withContext(Dispatchers.IO) {
                LocalSaver.saveText(ctx, name, text)
            }
            result.onSuccess {
                Feedback.done(ctx, getString(R.string.graph_saved) + "（本机留存版）")
            }.onFailure { e -> Feedback.fail(ctx, e, "没存上：${e.message ?: "未知原因"}") }
        }
    }

    /** 人能读的清单 + 末尾附原始 JSON，给家里人看和给程序复查两不误 */
    private fun buildText(s: GraphSnapshot): String {
        val sb = StringBuilder()
        sb.append("忆述 · 记忆图谱\n")
        sb.append("第 ${s.version} 版 · ${s.createdAt?.replace("T", " ")?.take(16).orEmpty()}\n")
        if (s.note.isNotBlank()) sb.append("${s.note}\n")
        sb.append('\n')
        s.graph?.let { appendGraph(sb, it) }
        sb.append("【原始图谱 JSON】\n")
        sb.append(s.rawJson.ifBlank { "{}" })
        return sb.toString()
    }

    /** 没连上服务器时用：屏幕上这张图原样落到手机 */
    private fun buildTextFromGraph(g: MemoirGraph): String {
        val sb = StringBuilder()
        sb.append("忆述 · 记忆图谱（本机留存）\n")
        sb.append("没连上服务器，这是手机上存的那一张图\n")
        sb.append("存于 ${SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.CHINA).format(Date())}\n\n")
        appendGraph(sb, g)
        return sb.toString()
    }

    private fun appendGraph(sb: StringBuilder, g: MemoirGraph) {
        sb.append("事件 ${g.events} 件 · 人物 ${g.nodes.count { !it.ego }} 人 · 关系 ${g.edges.size} 条\n\n")
        sb.append("【人物】\n")
        g.nodes.forEach { n ->
            val year = if (n.firstSeenYear != null) " · ${n.firstSeenYear} 年起" else ""
            sb.append("· ${n.name}（${n.relation}）出现 ${n.eventCount} 次$year\n")
        }
        sb.append("\n【关系】\n")
        val names = g.nodes.associate { it.id to it.name }
        g.edges.forEach { e ->
            val from = names[e.source] ?: e.source
            val to = names[e.target] ?: e.target
            sb.append("· $from — $to（共同 ${e.weight} 次）\n")
        }
        sb.append('\n')
    }

    /** 离线横幅：null 表示已联网拿到最新，收起来 */
    private fun showOffline(msg: String?, isWarn: Boolean) {
        if (_b == null) return
        if (msg.isNullOrBlank()) {
            b.tvGraphOffline.visibility = View.GONE
            return
        }
        b.tvGraphOffline.text = msg
        b.tvGraphOffline.setTextColor(
            ContextCompat.getColor(
                requireContext(),
                if (isWarn) R.color.warning else R.color.text_hint
            )
        )
        b.tvGraphOffline.visibility = View.VISIBLE
    }

    private fun showEmpty(msg: String) {
        if (_b == null) return
        b.graphView.visibility = View.GONE
        b.tvGraphEmpty.visibility = View.VISIBLE
        b.tvGraphEmpty.text = msg
        b.tvGraphHint.text = getString(R.string.graph_legend)
        b.tvStatEvents.text = "—"
        b.tvStatPeople.text = "—"
        b.tvStatYears.text = "—"
        b.tvGraphYears.text = ""
    }

    private fun toast(msg: String) {
        if (isAdded) Toast.makeText(requireContext(), msg, Toast.LENGTH_SHORT).show()
    }

    override fun onDestroyView() {
        selected = null
        _b = null
        super.onDestroyView()
    }
}
