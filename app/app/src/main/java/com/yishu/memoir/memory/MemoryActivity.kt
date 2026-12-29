package com.yishu.memoir.memory

import android.content.Context
import com.yishu.memoir.util.FontScale
import android.os.Bundle
import androidx.appcompat.app.AppCompatActivity
import com.yishu.memoir.databinding.ActivityMemoryBinding

/**
 * 时间线 / 人物二级页。
 *
 * 设计稿底部只有「记录 / 图谱 / 回忆」三屏，原三 Tab 容器挪到这里，
 * 从记录页已有的「查看全部 ›」进入，视觉零改动、功能零丢失。
 */
class MemoryActivity : AppCompatActivity() {

    override fun attachBaseContext(newBase: Context) {
        super.attachBaseContext(FontScale.wrap(newBase))
    }

    private lateinit var b: ActivityMemoryBinding

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        b = ActivityMemoryBinding.inflate(layoutInflater)
        setContentView(b.root)
        FontScale.relax(b.root)
        b.btnBack.setOnClickListener { finish() }

        if (savedInstanceState == null) {
            supportFragmentManager.beginTransaction()
                .replace(b.memoryHost.id, MemoryFragment())
                .commit()
        }
    }
}
