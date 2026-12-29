package com.yishu.memoir.memory

import android.content.Intent
import com.yishu.memoir.util.FontScale
import android.os.Bundle
import android.view.View
import androidx.fragment.app.Fragment
import androidx.lifecycle.lifecycleScope
import androidx.recyclerview.widget.LinearLayoutManager
import com.yishu.memoir.Config
import com.yishu.memoir.R
import com.yishu.memoir.databinding.FragmentListBinding
import com.yishu.memoir.net.Api
import com.yishu.memoir.util.LocalCache
import kotlinx.coroutines.launch

/** 人物：卡片列表，点进去看这个人出现在哪些事里 */
class PeopleFragment : Fragment(R.layout.fragment_list) {

    private var _b: FragmentListBinding? = null
    private val b get() = _b!!

    private lateinit var adapter: PersonAdapter

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        super.onViewCreated(view, savedInstanceState)
        FontScale.relax(view)
        _b = FragmentListBinding.bind(view)

        adapter = PersonAdapter { p ->
            startActivity(Intent(requireContext(), PersonDetailActivity::class.java).apply {
                putExtra(PersonDetailActivity.EXTRA_ID, p.id)
                putExtra(PersonDetailActivity.EXTRA_NAME, p.name)
                putExtra(PersonDetailActivity.EXTRA_RELATION, p.relation)
                putExtra(PersonDetailActivity.EXTRA_BG, p.background)
            })
        }

        b.recycler.layoutManager = LinearLayoutManager(requireContext())
        b.recycler.adapter = adapter

        b.swipe.setOnRefreshListener { load() }
        b.swipe.setColorSchemeResources(R.color.warm_primary)

        load()
    }

    /** 供容器切换 Tab 时刷新 */
    fun reload() {
        if (_b != null) load()
    }

    /** 同时间线：先亮手机上那一份，联网回来再换新的 */
    private fun load() {
        if (!isAdded || _b == null) return
        val api = Api(requireContext())

        // 服务端人物表没成功过时，用手机里的事件自己把出现过的「人」整理出来 ——
        // 人物页本来也不该因为一次请求失败就空白
        val cached = api.peopleCached()?.takeIf { it.isNotEmpty() } ?: api.localPeople()
        if (!cached.isNullOrEmpty()) {
            adapter.submit(cached)
            showMessage(null, false)
            val serverAt = api.peopleCachedAt()
            showOffline(
                if (serverAt > 0L) getString(R.string.offline_cache_fmt, LocalCache.ago(serverAt))
                else "现在连不上服务，这些人是从手机上存的事件里找出来的",
                false,
            )
        }

        if (!Config.isConfigured(requireContext())) {
            if (cached.isNullOrEmpty()) {
                showMessage("还没设置上传凭证，去设置里填一下", true)
            }
            b.swipe.isRefreshing = false
            return
        }

        viewLifecycleOwner.lifecycleScope.launch {
            api.people().onSuccess { list ->
                if (_b == null) return@onSuccess
                adapter.submit(list)
                if (list.isEmpty()) showMessage(getString(R.string.memory_empty_people), false)
                else showMessage(null, false)
                showOffline(null, false)
            }.onFailure { e ->
                if (_b == null) return@onFailure
                if (cached.isNullOrEmpty()) {
                    showMessage(
                        "手机上还没存下人物。等网络好一点打开这一页一次，它就会留在这里。" +
                            (e.message?.let { "\n\n（这一次没连上：$it）" } ?: ""),
                        true,
                    )
                } else {
                    showOffline(
                        getString(R.string.offline_only_fmt, LocalCache.ago(api.peopleCachedAt())),
                        true,
                    )
                }
            }
            b.swipe.isRefreshing = false
        }
    }

    private fun showOffline(msg: String?, isWarn: Boolean) {
        if (_b == null) return
        if (msg.isNullOrBlank()) {
            b.tvOffline.visibility = View.GONE
            return
        }
        b.tvOffline.text = msg
        b.tvOffline.setTextColor(
            androidx.core.content.ContextCompat.getColor(
                requireContext(),
                if (isWarn) R.color.warning else R.color.text_hint
            )
        )
        b.tvOffline.visibility = View.VISIBLE
    }

    private fun showMessage(msg: String?, isError: Boolean) {
        if (msg.isNullOrBlank()) {
            b.emptyView.visibility = View.GONE
            b.recycler.visibility = View.VISIBLE
        } else {
            b.tvEmpty.text = msg
            b.tvEmpty.setTextColor(
                androidx.core.content.ContextCompat.getColor(
                    requireContext(),
                    if (isError) R.color.warning else R.color.text_hint
                )
            )
            b.emptyView.visibility = View.VISIBLE
            b.recycler.visibility = View.GONE
        }
    }

    override fun onDestroyView() {
        _b = null
        super.onDestroyView()
    }
}
