package com.yishu.memoir.memory

import android.app.AlertDialog
import android.content.Context
import android.text.Editable
import android.text.TextWatcher
import android.view.LayoutInflater
import android.view.View
import android.widget.Toast
import com.yishu.memoir.databinding.DialogTermFixBinding
import com.yishu.memoir.net.Api
import com.yishu.memoir.net.TermHit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/**
 * 名词纠错（2026-12-15 改版）。
 *
 * 一个词在所有地方一次改全：人物档案改名（重名自动合并）、地点改名、
 * 事件摘要/正文/原话/故事线标题里的叫法一起换。
 *
 * 流程：先看影响面 → 同一个窗口里出现红底警告、按钮变成「确定改」→ 再点才真改。
 * 改了输入就作废旧预览，不会拿旧的数字去改新的词。
 */
object TermFixDialog {

    fun show(ctx: Context, scope: CoroutineScope, onDone: () -> Unit = {}) {
        val b = DialogTermFixBinding.inflate(LayoutInflater.from(ctx))
        val api = Api(ctx)

        val dlg = AlertDialog.Builder(ctx)
            .setTitle("名词纠错")
            .setView(b.root)
            .setNegativeButton("取消", null)
            .setPositiveButton("改这些地方", null)
            .create()

        var previewHit: TermHit? = null
        var previewedOld = ""
        var confirming = false
        var busy = false

        dlg.setOnShowListener {
            val pos = dlg.getButton(AlertDialog.BUTTON_POSITIVE)
            val neg = dlg.getButton(AlertDialog.BUTTON_NEGATIVE)

            fun resetPreview() {
                if (busy) return
                previewHit = null
                previewedOld = ""
                confirming = false
                b.tvTermPreview.text = ""
                b.tvTermWarning.visibility = View.GONE
                b.tvTermError.visibility = View.GONE
                pos.text = "改这些地方"
                pos.isEnabled = true
                b.btnTermPreview.isEnabled = true
            }

            val watcher = object : TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
                override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) = Unit
                override fun afterTextChanged(s: Editable?) = resetPreview()
            }
            b.etTermOld.addTextChangedListener(watcher)
            b.etTermNew.addTextChangedListener(watcher)

            fun applyReplace(old: String, new: String) {
                busy = true
                pos.isEnabled = false
                neg.isEnabled = false
                pos.text = "正在改…"
                b.tvTermError.visibility = View.GONE
                scope.launch {
                    api.termReplace(old, new)
                        .onSuccess { r ->
                            busy = false
                            Toast.makeText(ctx, "改好了：" + r.summary(), Toast.LENGTH_LONG).show()
                            dlg.dismiss()
                            onDone()
                        }
                        .onFailure { e ->
                            busy = false
                            pos.isEnabled = true
                            neg.isEnabled = true
                            pos.text = "确定改"
                            b.tvTermError.text = "没改成：${e.message ?: "网络不通"}"
                            b.tvTermError.visibility = View.VISIBLE
                        }
                }
            }

            b.btnTermPreview.setOnClickListener {
                val old = b.etTermOld.text.toString().trim()
                if (old.isBlank()) {
                    Toast.makeText(ctx, "先填「原来叫错的」那个词", Toast.LENGTH_SHORT).show()
                    return@setOnClickListener
                }
                b.btnTermPreview.isEnabled = false
                b.tvTermPreview.text = "正在数…"
                b.tvTermWarning.visibility = View.GONE
                b.tvTermError.visibility = View.GONE
                scope.launch {
                    api.termPreview(old)
                        .onSuccess { hit ->
                            b.btnTermPreview.isEnabled = true
                            previewHit = hit
                            previewedOld = old
                            confirming = false
                            b.tvTermPreview.text = describe(hit)
                            pos.text = "改这些地方"
                            pos.isEnabled = !hit.nothingToDo
                        }
                        .onFailure { e ->
                            b.btnTermPreview.isEnabled = true
                            previewHit = null
                            previewedOld = ""
                            confirming = false
                            b.tvTermPreview.text = "没查成：${e.message ?: "网络不通"}"
                            pos.text = "改这些地方"
                            pos.isEnabled = true
                        }
                }
            }

            pos.setOnClickListener {
                if (busy) return@setOnClickListener
                val old = b.etTermOld.text.toString().trim()
                val new = b.etTermNew.text.toString().trim()
                when {
                    old.isBlank() -> {
                        Toast.makeText(ctx, "先填「原来叫错的」那个词", Toast.LENGTH_SHORT).show()
                        return@setOnClickListener
                    }
                    new.isBlank() -> {
                        Toast.makeText(ctx, "再填「应该叫什么」", Toast.LENGTH_SHORT).show()
                        return@setOnClickListener
                    }
                    old == new -> {
                        Toast.makeText(ctx, "前后是同一个词，没得改", Toast.LENGTH_SHORT).show()
                        return@setOnClickListener
                    }
                }

                val hit = previewHit
                if (confirming && previewedOld == old && hit != null) {
                    if (hit.nothingToDo) {
                        Toast.makeText(ctx, "没有事件里出现「${hit.old.ifBlank { old }}」，不用改", Toast.LENGTH_SHORT).show()
                        return@setOnClickListener
                    }
                    applyReplace(old, new)
                    return@setOnClickListener
                }

                // 还没预览过（或词改过了）：先数清楚影响面，不直接改
                busy = true
                pos.isEnabled = false
                neg.isEnabled = false
                pos.text = "正在看会影响哪些地方…"
                b.tvTermWarning.visibility = View.GONE
                b.tvTermError.visibility = View.GONE
                scope.launch {
                    api.termPreview(old)
                        .onSuccess { h ->
                            busy = false
                            neg.isEnabled = true
                            previewHit = h
                            previewedOld = old
                            b.tvTermPreview.text = describe(h)
                            if (h.nothingToDo) {
                                confirming = false
                                pos.text = "改这些地方"
                                pos.isEnabled = true
                                return@onSuccess
                            }
                            confirming = true
                            pos.text = "确定改"
                            pos.isEnabled = true
                            b.tvTermWarning.text = buildString {
                                append("确认要把「$old」全部改成「$new」吗？\n")
                                if (h.people.isNotEmpty()) append("人物档案「${h.people.joinToString("、")}」会改名；\n")
                                if (h.places.isNotEmpty()) append("地点「${h.places.joinToString("、")}」会改名；\n")
                                append("这是批量修改，改完不能一键撤销。")
                            }
                            b.tvTermWarning.visibility = View.VISIBLE
                        }
                        .onFailure { e ->
                            busy = false
                            neg.isEnabled = true
                            pos.isEnabled = true
                            pos.text = "改这些地方"
                            b.tvTermError.text = "没查成：${e.message ?: "网络不通"}"
                            b.tvTermError.visibility = View.VISIBLE
                        }
                }
            }
        }

        dlg.show()
    }

    private fun describe(hit: TermHit): String {
        if (hit.nothingToDo) {
            return "没有事件里出现「${hit.old}」。换个写法再试，或者这个词本来就没写错。"
        }
        return buildString {
            append("「${hit.old}」")
            if (hit.people.isNotEmpty()) append("是人物档案：${hit.people.joinToString("、")}；")
            if (hit.places.isNotEmpty()) append("是地点：${hit.places.joinToString("、")}；")
            append("出现在 ${hit.events} 条事件里")
            if (hit.samples.isNotEmpty()) {
                append("\n")
                hit.samples.forEach { append("· ").append(it).append("\n") }
            }
        }.trimEnd()
    }
}
