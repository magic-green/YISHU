package com.yishu.memoir.memory

import android.content.Intent
import com.yishu.memoir.util.FontScale
import android.os.Bundle
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import androidx.fragment.app.Fragment
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import androidx.recyclerview.widget.LinearLayoutManager
import androidx.recyclerview.widget.RecyclerView
import com.yishu.memoir.Config
import com.yishu.memoir.R
import com.yishu.memoir.databinding.FragmentDocsBinding
import com.yishu.memoir.databinding.ItemDocBinding
import com.yishu.memoir.net.Api
import com.yishu.memoir.net.MemoirDoc
import com.yishu.memoir.util.LocalSaver
import com.yishu.memoir.util.Feedback
import com.yishu.memoir.util.PageSettings
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import kotlinx.coroutines.launch

/**
 * 文学回忆录（2026-12-15：手机只读和存到本机，不再生成新的一版）。
 *
 * 新成书 / 更新版本是低频操作，留在电脑工作台上做；手机上只列已有的篇目，
 * 点开就能读，点「存手机」离线也能看。补录缺口看补录清单。
 */
class DocFragment : Fragment(R.layout.fragment_docs) {

    private var _b: FragmentDocsBinding? = null
    private val b get() = _b!!
    private val adapter = DocAdapter(
        onClick = { d -> open(d) },
        onSave = { d -> saveDoc(d) },
    )

    /** 版本筛选：默认看设置页保存的值（右上角齿轮可改），旧版一直留着能翻回来 */
    private var scope = "latest"

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        super.onViewCreated(view, savedInstanceState)
        FontScale.relax(view)
        _b = FragmentDocsBinding.bind(view)
        // 🔴 2026-11-27：文本是产物、结构是骨架，两件事放一起。
        b.btnOpenOutline.setOnClickListener {
            startActivity(Intent(requireContext(), BookActivity::class.java))
        }
        // 2026-12-02：手动刷新。自动同步照做，但这个按键是兜底的——
        // 外网不稳的时候人得有个地方能自己按一下，而不是干等。
        b.btnRefreshDocs.setOnClickListener {
            b.tvDocHint.text = getString(R.string.doc_refreshing)
            loadStatus()
            reload()
        }
        // 状态没读上时点这张卡就重读 —— 隧道抖一下不该逼用户杀进程重进
        b.cardStatus.setOnClickListener {
            b.tvSinceDoc.text = "正在重读…"
            loadStatus()
        }
        b.filterLatest.setOnClickListener { setScope("latest") }
        b.filterHistory.setOnClickListener { setScope("history") }
        b.filterAll.setOnClickListener { setScope("all") }
        scope = PageSettings.docScope(requireContext())
        setScopeUi()
        b.recycler.layoutManager = LinearLayoutManager(requireContext())
        b.recycler.adapter = adapter
        loadStatus()
        reload()
    }

    // ── 顶部状态：最后录音 / 最后成文 / 之后又录了多少字 ──────────
    /**
     * 用户要求「一进来就看见要不要更新一版」。
     * 先摆手机里存的那份（不转圈），联网回来再刷新；断网时明说这是旧数据。
     *
     * 🔴 2026-11-28 修：原来失败路径什么都不做，一次没读上就永远停在一排「—」，
     *    看着像「我没录过音」。现在失败会明说没读到，并且点这张卡就能重试。
     */
    private fun loadStatus(retryLeft: Int = 1) {
        if (_b == null) return
        val api = Api(requireContext())
        val cached = api.docStatusCached()
        cached?.let { renderStatus(it, stale = true) }
        if (!Config.isConfigured(requireContext())) {
            if (cached == null) renderStatusDown("还没设置上传凭证")
            return
        }
        viewLifecycleOwner.lifecycleScope.launch {
            api.docStatus()
                .onSuccess { st ->
                    if (_b == null) return@onSuccess
                    renderStatus(st, stale = false)
                }
                .onFailure { e ->
                    if (_b == null) return@onFailure
                    // 隧道偶发抖一下很常见，自动再试一次再认输
                    if (retryLeft > 0) {
                        delay(1200)
                        if (_b != null) loadStatus(retryLeft - 1)
                    } else {
                        renderStatusDown(e.message)
                    }
                }
        }
    }

    /** 一次都没读到：不留一排「—」，直接说没连上，并允许点卡片重试 */
    private fun renderStatusDown(why: String?) {
        if (_b == null) return
        b.tvLastRecording.text = "最后一次录音：没读到"
        b.tvLastExtract.text = "最后一次提取事件：没读到"
        b.tvLastDoc.text = "最后一次成文：没读到"
        b.tvSinceDoc.text = "⚠ 没连上电脑" +
            (if (!why.isNullOrBlank()) "（$why）" else "") + " · 点这张卡重试"
        b.tvSinceDoc.setTextColor(ContextCompat.getColor(requireContext(), R.color.warning))
        b.tvStatusOffline.visibility = View.GONE
    }

    /**
     * 四个时间点按发生顺序排：录音 → 转写 → 提取事件 → 成文。
     * 用户 2026-11-28 明确只要一件事：「提取事件」和「成文」之间差了多少事件字数。
     */
    private fun renderStatus(st: com.yishu.memoir.net.DocStatus, stale: Boolean) {
        if (_b == null) return
        b.tvLastRecording.text = "最后一次录音：${fmtWhen(st.lastRecordingAt)}" +
            if (st.asrPending > 0) "（还有 ${st.asrPending} 段在转写）" else ""
        b.tvLastExtract.text = if (st.lastExtractAt.isNullOrBlank()) {
            "最后一次提取事件：还没有"
        } else {
            "最后一次提取事件：${fmtWhen(st.lastExtractAt)}"
        }
        b.tvLastDoc.text = if (st.lastDocAt.isNullOrBlank()) {
            "最后一次成文：还没有写过"
        } else {
            val t = st.lastDocTitle.ifBlank { "回忆录" }
            val v = if (st.lastDocVersion > 0) " 第 ${st.lastDocVersion} 版" else ""
            val w = if (st.lastDocWordCount > 0) "，${st.lastDocWordCount} 字" else ""
            "最后一次成文：${fmtWhen(st.lastDocAt)}（《$t》$v$w）"
        }
        b.tvSinceDoc.text = when {
            st.lastDocAt.isNullOrBlank() && st.eventsSinceDoc <= 0 -> "还没有可成文的事件"
            st.eventsSinceDoc <= 0 -> "已经是最新的：成文后没再提取到新事件"
            else -> "成文之后新增 ${st.eventsSinceDoc} 件事" +
                (if (st.eventCharsSinceDoc > 0) "，约 ${st.eventCharsSinceDoc} 字" else "") +
                " —— 家里人在电脑上可以更新一版"
        }
        // 上一次可能是「没读到」的告警色，读通后必须改回来
        b.tvSinceDoc.setTextColor(ContextCompat.getColor(requireContext(), R.color.text_secondary))
        b.tvStatusOffline.visibility = if (stale) View.VISIBLE else View.GONE
        b.tvStatusOffline.text = "离线 · 这是本机上次存的状态"
    }

    /** 后端已按本地墙上时间返回（yyyy-MM-ddTHH:mm:ss），这里只做显示格式化 */
    private fun fmtWhen(iso: String?): String {
        if (iso.isNullOrBlank()) return "还没有"
        return runCatching {
            val raw = iso.replace("T", " ").take(19)
            val f = java.text.SimpleDateFormat("yyyy-MM-dd HH:mm:ss", java.util.Locale.CHINA)
            val d = f.parse(raw) ?: return iso
            java.text.SimpleDateFormat("M月d日 HH:mm", java.util.Locale.CHINA).format(d)
        }.getOrDefault(iso)
    }

    private fun setScope(s: String) {
        if (scope == s) return
        scope = s
        setScopeUi()
        reload()
    }

    private fun setScopeUi() {
        if (_b == null) return
        val on = requireContext().getColor(R.color.warm_primary)
        val off = requireContext().getColor(R.color.text_secondary)
        b.filterLatest.setTextColor(if (scope == "latest") on else off)
        b.filterHistory.setTextColor(if (scope == "history") on else off)
        b.filterAll.setTextColor(if (scope == "all") on else off)
    }

    /** 把这一版正文存到手机「下载/回忆录」，文件名带标题、版号、日期 */
    private fun saveDoc(d: MemoirDoc) {
        val ctx = requireContext()
        Feedback.busy(ctx, "正在把这一版存到手机…")
        viewLifecycleOwner.lifecycleScope.launch {
            Api(ctx).docDetail(d.id).onSuccess { full ->
                val body = full.content.ifBlank { "（这一版正文是空的）" }
                val date = full.createdAt?.replace("T", " ")?.take(16).orEmpty()
                val header = "${full.title}\n第 ${full.version} 版 · ${full.wordCount} 字 · $date\n\n"
                val name = "回忆录_" + LocalSaver.safeName(full.title) +
                    "_第${full.version}版_" +
                    LocalSaver.safeName(full.createdAt?.take(10) ?: "未标日期") + ".txt"
                val result = withContext(Dispatchers.IO) {
                    LocalSaver.saveText(ctx, name, header + body)
                }
                result.onSuccess { Feedback.done(ctx, getString(R.string.doc_saved)) }
                    .onFailure { e -> Feedback.fail(ctx, e, "没存上：${e.message ?: "未知原因"}") }
            }.onFailure { e ->
                Feedback.fail(ctx, e, "读不到这一版：${e.message ?: "未知原因"}")
            }
        }
    }

    fun reload() {
        if (!isAdded || _b == null) return
        val ctx = requireContext()
        val api = Api(ctx)
        // 🔴 先看本机（2026-11-27）：书稿是最终产物，隧道一抖不能让页面空白。
        val cached = api.docsCached(scope)
        val cachedAt = api.docsCachedAt(scope)
        if (!cached.isNullOrEmpty()) {
            adapter.submit(cached)
            b.recycler.visibility = View.VISIBLE
            b.tvEmpty.visibility = View.GONE
            val ageMin = (System.currentTimeMillis() - cachedAt) / 60000L
            b.tvDocHint.text = "本机存的 ${cached.size} 篇${if (ageMin > 0) "（${ageMin} 分钟前）" else ""} · 正在核对电脑上的新版本…"
        }
        if (!Config.isConfigured(ctx)) {
            if (cached.isNullOrEmpty()) showEmpty("还没设置上传凭证，去设置里填一下")
            return
        }
        if (cached.isNullOrEmpty()) b.tvDocHint.setText(R.string.doc_hint_loading)
        viewLifecycleOwner.lifecycleScope.launch {
            api.docs(scope)
                .onSuccess { list ->
                    if (_b == null) return@onSuccess
                    adapter.submit(list)
                    if (list.isEmpty()) {
                        // 联网成功但确实没书稿：本机缓存也清掉，别拿旧稿冒充
                        showEmpty(getString(R.string.doc_empty))
                    } else {
                        b.recycler.visibility = View.VISIBLE
                        b.tvEmpty.visibility = View.GONE
                        b.tvDocHint.text = "共 ${list.size} 篇 · 点开就能读"
                    }
                }
                .onFailure {
                    if (_b == null) return@onFailure
                    if (!cached.isNullOrEmpty()) {
                        // 联网失败但本机有稿：保留缓存，只把原因说清（铁律：不给老人抛 HTTP 原文）
                        b.tvDocHint.text = "这次没连上电脑，先给您看本机存的 ${cached.size} 篇"
                    } else {
                        showEmpty("暂时读不到电脑上的书稿，联网后再来看看")
                    }
                }
        }
    }

    private fun showEmpty(msg: String) {
        b.recycler.visibility = View.GONE
        b.tvEmpty.visibility = View.VISIBLE
        b.tvEmpty.text = msg
        b.tvDocHint.text = getString(R.string.doc_hint_empty)
    }

    private fun open(d: MemoirDoc) {
        startActivity(
            Intent(requireContext(), DocActivity::class.java)
                .putExtra("doc_id", d.id)
                .putExtra("doc_title", d.title)
        )
    }

    override fun onResume() {
        super.onResume()
        // 设置页改过默认筛选就读新的（右上角齿轮）
        if (_b != null && scope != PageSettings.docScope(requireContext())) {
            scope = PageSettings.docScope(requireContext())
            setScopeUi()
        }
        if (_b != null) {
            loadStatus()  // 录完音回来，「又录了多少字」要跟着变
            reload()
        }
    }

    override fun onDestroyView() {
        _b = null
        super.onDestroyView()
    }
}

private class DocAdapter(
    private val onClick: (MemoirDoc) -> Unit,
    private val onSave: (MemoirDoc) -> Unit,
) : RecyclerView.Adapter<DocAdapter.VH>() {

    private val items = ArrayList<MemoirDoc>()

    fun submit(list: List<MemoirDoc>) {
        items.clear()
        items.addAll(list)
        notifyDataSetChanged()
    }

    class VH(val b: ItemDocBinding) : RecyclerView.ViewHolder(b.root)

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): VH =
        VH(ItemDocBinding.inflate(LayoutInflater.from(parent.context), parent, false))

    override fun getItemCount(): Int = items.size

    override fun onBindViewHolder(holder: VH, position: Int) {
        if (position == RecyclerView.NO_POSITION) return
        val d = items.getOrNull(position) ?: return
        holder.b.tvDocTitle.text = d.title
        // 摘要：MemoirDoc 无 excerpt 字段，取正文前 30 字；空正文用占位文案
        val body = d.content.trim()
        holder.b.tvDocExcerpt.text = if (body.isEmpty()) {
            "点开读这一章的故事"
        } else {
            "「${body.take(30)}……」"
        }
        val ts = d.createdAt?.replace("T", " ")?.take(16).orEmpty()
        holder.b.tvDocMeta.text = "${d.wordCount} 字  ·  第 ${d.version} 版  ·  $ts"
        holder.b.root.setOnClickListener { onClick(d) }
        holder.b.btnSaveDoc.setOnClickListener { onSave(d) }
    }
}
