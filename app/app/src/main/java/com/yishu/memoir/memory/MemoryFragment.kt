package com.yishu.memoir.memory

import android.os.Bundle
import com.yishu.memoir.util.FontScale
import android.view.View
import androidx.fragment.app.Fragment
import androidx.lifecycle.lifecycleScope
import com.google.android.material.tabs.TabLayout
import com.yishu.memoir.Config
import com.yishu.memoir.R
import com.yishu.memoir.databinding.FragmentMemoryBinding
import com.yishu.memoir.net.Api
import kotlinx.coroutines.launch

/**
 * 回忆展示容器：时间线 / 人物 / 关系 三个 Tab。
 *
 * 不用 ViewPager2：老人滑一下屏幕就换页，容易迷路；
 * 必须点 Tab 才切，位置永远可预期。
 */
class MemoryFragment : Fragment(R.layout.fragment_memory) {

    private var _b: FragmentMemoryBinding? = null
    private val b get() = _b!!

    private lateinit var timeline: TimelineFragment
    private lateinit var people: PeopleFragment
    private lateinit var graph: GraphFragment
    private var current: Fragment? = null

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        super.onViewCreated(view, savedInstanceState)
        FontScale.relax(view)
        _b = FragmentMemoryBinding.bind(view)

        val fm = childFragmentManager
        timeline = fm.findFragmentByTag("t_timeline") as? TimelineFragment ?: TimelineFragment()
        people = fm.findFragmentByTag("t_people") as? PeopleFragment ?: PeopleFragment()
        graph = fm.findFragmentByTag("t_graph") as? GraphFragment ?: GraphFragment()

        b.tabLayout.addTab(b.tabLayout.newTab().setText(R.string.memory_tab_timeline))
        b.tabLayout.addTab(b.tabLayout.newTab().setText(R.string.memory_tab_people))
        b.tabLayout.addTab(b.tabLayout.newTab().setText(R.string.memory_tab_graph))

        b.tabLayout.addOnTabSelectedListener(object : TabLayout.OnTabSelectedListener {
            override fun onTabSelected(tab: TabLayout.Tab) = switchTo(tab.position)
            override fun onTabUnselected(tab: TabLayout.Tab) {}
            override fun onTabReselected(tab: TabLayout.Tab) {
                when (tab.position) {
                    0 -> timeline.reload()
                    1 -> people.reload()
                    else -> graph.reload()
                }
            }
        })

        switchTo(0)
        loadSummary()
    }

    private fun switchTo(index: Int) {
        val target = when (index) {
            0 -> timeline
            1 -> people
            else -> graph
        }
        val fm = childFragmentManager
        val tx = fm.beginTransaction()
        if (!target.isAdded) {
            tx.add(R.id.tabHost, target, tagOf(target))
        }
        current?.let { if (it !== target && it.isAdded) tx.hide(it) }
        tx.show(target)
        // 用 commitAllowingStateLoss 而非 commitNow：onViewCreated 里立刻提交
        // 会撞上「FragmentManager is already executing transactions」
        tx.commitAllowingStateLoss()
        current = target

        // 切到某个 Tab 时刷新一次，保证刚录的内容能立刻看到
        when (index) {
            0 -> timeline.reload()
            1 -> people.reload()
            2 -> graph.reload()
        }
        loadSummary()
    }

    private fun tagOf(f: Fragment): String = when (f) {
        timeline -> "t_timeline"
        people -> "t_people"
        else -> "t_graph"
    }

    /** 顶部一行统计：断网时用手机存过的数字，别显示「加载失败」 */
    private fun loadSummary() {
        if (_b == null) return
        val api = Api(requireContext())
        val cached = api.statsCached()
        if (cached != null) {
            b.tvSummary.text = getString(
                R.string.memory_stat_fmt, cached.recordings, cached.events, cached.people
            ) + getString(R.string.offline_suffix)
        }
        if (!Config.isConfigured(requireContext())) {
            if (cached == null) b.tvSummary.text = "还没设置上传凭证"
            return
        }
        viewLifecycleOwner.lifecycleScope.launch {
            api.stats().onSuccess { u ->
                if (_b == null) return@onSuccess
                b.tvSummary.text = getString(
                    R.string.memory_stat_fmt, u.recordings, u.events, u.people
                )
            }.onFailure {
                if (_b == null) return@onFailure
                if (cached == null) b.tvSummary.text = getString(R.string.memory_load_failed)
            }
        }
    }

    override fun onDestroyView() {
        _b = null
        super.onDestroyView()
    }
}
