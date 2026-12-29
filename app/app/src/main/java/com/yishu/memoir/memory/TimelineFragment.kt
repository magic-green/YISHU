package com.yishu.memoir.memory

import android.app.AlertDialog
import com.yishu.memoir.util.FontScale
import android.os.Bundle
import android.view.View
import android.widget.Toast
import androidx.core.content.ContextCompat
import androidx.fragment.app.Fragment
import androidx.lifecycle.lifecycleScope
import androidx.recyclerview.widget.LinearLayoutManager
import com.yishu.memoir.Config
import com.yishu.memoir.R
import com.yishu.memoir.databinding.FragmentListBinding
import com.yishu.memoir.net.Api
import com.yishu.memoir.net.MemoirEvent
import com.yishu.memoir.net.OpQueue
import com.yishu.memoir.util.LocalCache
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * 时间线：按年份分组的事件列表。
 *
 * 三种操作，全部对应后端已有的接口：
 * - 展开 → GET /events/{id} 拉正文与原话
 * - 纠错 → PATCH /events/{id}，只传改过的字段
 * - 确认 / 作废 → POST /events/{id}/status
 *
 * 为什么纠错必须做在 App 里：老人的回忆都是语音转出来的，同音字、人名、
 * 地名几乎必错。让他自己改不了，等于把「我的回忆」变成「机器写的别人的回忆」。
 */
class TimelineFragment : Fragment(R.layout.fragment_list) {

    private var _b: FragmentListBinding? = null
    private val b get() = _b!!

    private lateinit var adapter: EventAdapter

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        super.onViewCreated(view, savedInstanceState)
        FontScale.relax(view)
        _b = FragmentListBinding.bind(view)

        adapter = EventAdapter(
            onRequestExpand = { event ->
                // 点开时去拉详情（列表接口不带 content / original_quote）
                viewLifecycleOwner.lifecycleScope.launch {
                    val api = Api(requireContext())
                    api.eventDetail(event.id).onSuccess { full ->
                        adapter.expandWith(full)
                    }.onFailure {
                        // 断网时先看手机上有没有存过这条的正文，
                        // 实在没有才退回摘要 —— 至少不是"点了没反应"
                        val local = api.eventDetailCached(event.id)
                        adapter.expandWith(
                            local ?: event.copy(content = event.summary, originalQuote = "")
                        )
                        if (local == null) toast("这条的详细内容还没存到手机，联网点开一次就会存下来")
                    }
                }
            },
            onEdit = { event -> openEdit(event) },
            onStatus = { event, status -> changeStatus(event, status) },
        )

        b.recycler.layoutManager = LinearLayoutManager(requireContext())
        b.recycler.adapter = adapter

        b.swipe.setOnRefreshListener { load(useCache = false) }
        b.swipe.setColorSchemeResources(R.color.warm_primary)
        b.btnConfirmAll.setOnClickListener { confirmAll() }

        load()
    }

    /** 供容器切换 Tab 时刷新 */
    fun reload() {
        if (_b != null) load()
    }

    /**
     * 先看手机，再联网。
     *
     * 为什么改成这个顺序：以前一进这个 Tab 就发请求，断网就只剩一句「没能连上」，
     * 老人会以为记录没了。现在先把上次存下来的那一份立刻摆出来（不转圈、不等），
     * 联网成功再换成新的；失败就留着旧的并说明「这是本机的、几时存的」。
     *
     * @param expandAfter 改完一条后重新拉列表，把这张卡在新数据里重新展开
     *   （否则改完就合上，老人会以为「改丢了」）
     * @param useCache 刚做完写操作时传 false：屏幕上已经有内容了，别再铺一遍旧的
     *   （否则被作废的那条会闪回来一下，老人会以为没作废成功）
     */
    private fun load(expandAfter: MemoirEvent? = null, useCache: Boolean = true) {
        if (!isAdded || _b == null) return
        val api = Api(requireContext())

        // ① 本地那一份
        val cached = if (expandAfter == null && useCache) api.timelineCached() else null
        if (!cached.isNullOrEmpty()) {
            adapter.submit(cached)
            updateConfirmAll(cached.count { it.isPending })
            showMessage(null, false)
            showOffline(getString(R.string.offline_cache_fmt, LocalCache.ago(api.timelineCachedAt())), false)
        }

        // ② 没凭证就没法联网，但不能因此把已有内容藏起来
        if (!Config.isConfigured(requireContext())) {
            if (cached.isNullOrEmpty()) {
                showMessage("还没设置上传凭证，去设置里填一下", true)
            }
            showOffline(
                if (cached.isNullOrEmpty()) "还没设置上传凭证，去设置里填一下"
                else getString(R.string.offline_only_fmt, LocalCache.ago(api.timelineCachedAt())),
                true,
            )
            b.swipe.isRefreshing = false
            return
        }

        // ③ 联网更新
        viewLifecycleOwner.lifecycleScope.launch {
            api.timeline(includePending = true).onSuccess { list ->
                if (_b == null) return@onSuccess
                adapter.submit(list)
                if (expandAfter != null) adapter.expandWith(expandAfter)
                updateConfirmAll(list.count { it.isPending })
                if (list.isEmpty()) {
                    showMessage(getString(R.string.memory_empty_timeline), false)
                } else {
                    showMessage(null, false)
                }
                showOffline(null, false)
            }.onFailure { e ->
                if (_b == null) return@onFailure
                if (cached.isNullOrEmpty()) {
                    b.btnConfirmAll.visibility = View.GONE
                    showMessage(e.message ?: getString(R.string.memory_load_failed), true)
                } else {
                    // 有本机留存就不报错，只说清楚"现在看的是哪一份"
                    showOffline(
                        getString(R.string.offline_only_fmt, LocalCache.ago(api.timelineCachedAt())),
                        true,
                    )
                }
            }
            b.swipe.isRefreshing = false
        }
    }

    /** 统一的「全部确认」条：数量为 0 就收起来 */
    private fun updateConfirmAll(pendingCount: Int) {
        if (_b == null) return
        b.btnConfirmAll.visibility = if (pendingCount > 0) View.VISIBLE else View.GONE
        if (pendingCount > 0) {
            b.btnConfirmAll.text = "有 $pendingCount 件整理好了，点这里一次确认"
        }
    }

    /** 顶部的离线横幅：null 表示联网拿到了最新内容，收起来 */
    private fun showOffline(msg: String?, isWarn: Boolean) {
        if (_b == null) return
        if (msg.isNullOrBlank()) {
            b.tvOffline.visibility = View.GONE
            return
        }
        b.tvOffline.text = msg
        b.tvOffline.setTextColor(
            ContextCompat.getColor(
                requireContext(),
                if (isWarn) R.color.warning else R.color.text_hint
            )
        )
        b.tvOffline.visibility = View.VISIBLE
    }

    // ── 纠错（2026-11-27 抽到 EventEditor，三个浏览入口共用）────
    private fun openEdit(event: MemoirEvent) {
        EventEditor.show(requireContext(), viewLifecycleOwner.lifecycleScope, event) { updated ->
            if (_b != null) load(updated)
        }
    }

    // ── 确认 / 作废 ─────────────────────────────────────────────
    private fun confirmAll() {
        AlertDialog.Builder(requireContext())
            .setMessage("把这些都确认下来？确认后会作为回忆录的素材。")
            .setNegativeButton("算了", null)
            .setPositiveButton("全部确认") { _, _ ->
                val ctx = requireContext()
                viewLifecycleOwner.lifecycleScope.launch {
                    OpQueue.enqueue(
                        ctx, OpQueue.KIND_EVENTS_BULK, "全部确认（待确认的都算）",
                        JSONObject().put("status", "confirmed"),
                    )
                    if (_b == null) return@launch
                    toast("已记下，马上提交")
                    OpQueue.kick(ctx)
                }
            }
            .show()
    }

    private fun changeStatus(e: MemoirEvent, status: String) {
        val restoring = e.isArchived
        val (msg, ok) = when {
            status == "archived" ->
                "确定这条不对吗？它会被移出成书素材，记录还留着可以追溯。" to "作废"
            restoring -> "把这条恢复回来？" to "恢复"
            else -> "确认这条是真的发生过？" to "确认"
        }
        AlertDialog.Builder(requireContext())
            .setMessage(msg)
            .setNegativeButton("算了", null)
            .setPositiveButton(ok) { _, _ -> applyStatus(e, status) }
            .show()
    }

    /**
     * 改状态：先进缓冲区，再让它在后台自己送。
     *
     * 2026-12-02 改。原来是 await 接口回来才动界面，外网一慢就干等，
     * owner 的原话是「点了事件确认还是半天不动」。
     * 现在：记账就返回，界面立刻按本地状态变，请求由 OpQueue 慢慢送。
     */
    private fun applyStatus(e: MemoirEvent, status: String) {
        val ctx = requireContext()
        viewLifecycleOwner.lifecycleScope.launch {
            OpQueue.enqueue(
                ctx, OpQueue.KIND_EVENT_STATUS,
                (if (status == "archived") "作废「" else "确认「") +
                    shortLabel(e) + "」",
                JSONObject().put("eventId", e.id).put("status", status),
            )
            if (_b == null) return@launch
            adapter.patchStatus(e.id, status)
            toast(if (status == "archived") "已记下作废，马上提交" else "已记下，马上提交")
            OpQueue.kick(ctx)
        }
    }

    /** 队列里的一句话标签，别把整段正文塞进去 */
    private fun shortLabel(e: MemoirEvent): String =
        (e.summary.ifBlank { e.content }).trim().take(16)

    // ── 视图辅助 ────────────────────────────────────────────────
    private fun showMessage(msg: String?, isError: Boolean) {
        if (msg.isNullOrBlank()) {
            b.emptyView.visibility = View.GONE
            b.recycler.visibility = View.VISIBLE
        } else {
            b.tvEmpty.text = msg
            b.tvEmpty.setTextColor(
                ContextCompat.getColor(
                    requireContext(),
                    if (isError) R.color.warning else R.color.text_hint
                )
            )
            b.emptyView.visibility = View.VISIBLE
            b.recycler.visibility = View.GONE
        }
    }

    private fun toast(msg: String) {
        if (isAdded) Toast.makeText(requireContext(), msg, Toast.LENGTH_SHORT).show()
    }

    override fun onDestroyView() {
        _b = null
        super.onDestroyView()
    }
}
