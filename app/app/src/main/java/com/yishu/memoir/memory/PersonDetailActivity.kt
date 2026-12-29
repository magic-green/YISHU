package com.yishu.memoir.memory

import android.content.Context
import com.yishu.memoir.util.FontScale
import android.os.Bundle
import android.view.View
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import androidx.recyclerview.widget.LinearLayoutManager
import com.yishu.memoir.databinding.ActivityPersonDetailBinding
import com.yishu.memoir.net.Api
import kotlinx.coroutines.launch

/** 某个人的所有回忆 */
class PersonDetailActivity : AppCompatActivity() {

    override fun attachBaseContext(newBase: Context) {
        super.attachBaseContext(FontScale.wrap(newBase))
    }

    companion object {
        const val EXTRA_ID = "person_id"
        const val EXTRA_NAME = "person_name"
        const val EXTRA_RELATION = "person_relation"
        const val EXTRA_BG = "person_bg"
    }

    private lateinit var b: ActivityPersonDetailBinding
    private lateinit var adapter: EventAdapter

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        b = ActivityPersonDetailBinding.inflate(layoutInflater)
        setContentView(b.root)
        FontScale.relax(b.root)

        val id = intent.getStringExtra(EXTRA_ID).orEmpty()
        val name = intent.getStringExtra(EXTRA_NAME).orEmpty()
        val relation = intent.getStringExtra(EXTRA_RELATION).orEmpty()
        val bg = intent.getStringExtra(EXTRA_BG).orEmpty()

        supportActionBar?.setDisplayHomeAsUpEnabled(true)
        title = name

        b.tvAvatar.text = name.take(1)
        b.tvName.text = name
        b.tvRelation.text = relation
        b.tvRelation.visibility = if (relation.isBlank()) View.GONE else View.VISIBLE
        b.tvBackground.text = bg
        b.tvBackground.visibility = if (bg.isBlank()) View.GONE else View.VISIBLE

        // 人物页只读：不传 onEdit / onStatus，卡片的操作行会自动隐藏
        adapter = EventAdapter(
            onRequestExpand = { event ->
                lifecycleScope.launch {
                    Api(this@PersonDetailActivity).eventDetail(event.id).onSuccess {
                        adapter.expandWith(it)
                    }
                }
            },
        )
        b.recycler.layoutManager = LinearLayoutManager(this)
        b.recycler.adapter = adapter

        if (id.isBlank()) {
            b.tvCount.text = "没有这个人的信息"
            return
        }
        lifecycleScope.launch {
            Api(this@PersonDetailActivity).personEvents(id).onSuccess { list ->
                adapter.submit(list)
                b.tvCount.text = "共 ${list.size} 件事"
            }.onFailure { e ->
                b.tvCount.text = e.message ?: "加载失败"
            }
        }
    }

    override fun onSupportNavigateUp(): Boolean {
        finish()
        return true
    }
}
