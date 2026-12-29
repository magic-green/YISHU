package com.yishu.memoir.memory

import android.app.AlertDialog
import android.content.Context
import android.view.LayoutInflater
import android.view.View
import android.widget.ScrollView
import android.widget.Toast
import com.yishu.memoir.R
import com.yishu.memoir.databinding.DialogEventEditorBinding
import com.yishu.memoir.net.Api
import com.yishu.memoir.net.EventField
import com.yishu.memoir.net.MemoirEvent
import com.yishu.memoir.net.OpQueue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * 事件纠错弹层（2026-12-15 改版）。
 *
 * 老人用得顺的三件事：
 *   ① 字段一项一项摆开，标签够大，输入框够高，不再挤在一团；
 *   ② 正文也能改（以前只能改一句话摘要，真正读的正文反而改不了）；
 *   ③ 保存时按钮变成「正在保存…」，失败不关窗、不丢已经打的字，并说清原因。
 *
 * 只提交改动过的字段（留空=不动），PATCH /events/{id}；
 * 如果这条本来待确认，改完顺手确认掉（他既然逐字核对过，就是认了这条）。
 */
object EventEditor {

    fun show(
        ctx: Context,
        scope: CoroutineScope,
        event: MemoirEvent,
        onSaved: (MemoirEvent) -> Unit = {},
    ) {
        val api = Api(ctx)
        scope.launch {
            // 列表接口不带正文与原话，先补一次详情，避免用空值覆盖线上内容。
            // 断网时用手机上存过的那份，改完提交会失败并明确告知。
            val detail = try {
                api.eventDetail(event.id).getOrElse {
                    api.eventDetailCached(event.id) ?: event
                }
            } catch (e: Exception) {
                api.eventDetailCached(event.id) ?: event
            }
            showDialog(ctx, scope, detail, onSaved)
        }
    }

    private fun showDialog(
        ctx: Context,
        scope: CoroutineScope,
        e: MemoirEvent,
        onSaved: (MemoirEvent) -> Unit,
    ) {
        val b = DialogEventEditorBinding.inflate(LayoutInflater.from(ctx))

        val current = mapOf(
            EventField.SUMMARY to e.summary,
            EventField.CONTENT to e.content,
            EventField.TIME_LABEL to e.timeLabel,
            // 人物在后端是关联表，这里用「顿号分隔」展示，保存时再拆成数组
            EventField.PEOPLE to e.people.joinToString("、"),
            EventField.PLACE to e.place,
            EventField.ORIGINAL_QUOTE to e.originalQuote,
            EventField.EMOTION to e.emotion,
            EventField.CHAPTER to e.chapter,
        )
        val inputs = mapOf(
            EventField.SUMMARY to b.etEditSummary,
            EventField.CONTENT to b.etEditContent,
            EventField.TIME_LABEL to b.etEditTime,
            EventField.PEOPLE to b.etEditPeople,
            EventField.PLACE to b.etEditPlace,
            EventField.ORIGINAL_QUOTE to b.etEditQuote,
            EventField.EMOTION to b.etEditEmotion,
            EventField.CHAPTER to b.etEditChapter,
        )
        inputs.forEach { (f, et) -> et.setText(current[f].orEmpty()) }

        val dlg = AlertDialog.Builder(ctx)
            .setTitle("改一下这条")
            .setView(b.root)
            .setNegativeButton("取消", null)
            .setPositiveButton("保存修改", null)
            .create()

        var saving = false

        dlg.setOnShowListener {
            dlg.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                if (saving) return@setOnClickListener
                val changes = LinkedHashMap<String, String>()
                inputs.forEach { (f, et) ->
                    val now = et.text.toString().trim()
                    val was = current[f].orEmpty().trim()
                    if (now.isNotEmpty() && now != was) changes[f.key] = now
                }
                if (changes.isEmpty()) {
                    Toast.makeText(ctx, "没有改动", Toast.LENGTH_SHORT).show()
                    return@setOnClickListener
                }
                saving = true
                val pos = dlg.getButton(AlertDialog.BUTTON_POSITIVE)
                pos.isEnabled = false
                pos.text = "正在保存…"
                b.tvEditError.visibility = View.GONE

                scope.launch {
                    val result = try {
                        Api(ctx).patchEvent(e.id, changes)
                    } catch (err: Exception) {
                        Result.failure(err)
                    }
                    result
                        .onSuccess { updated ->
                            var done = updated
                            var confirmed = false
                            if (e.isPending) {
                                // 改完顺手确认：他逐字核对过，就是把这条认下了
                                runCatching {
                                    OpQueue.enqueue(
                                        ctx, OpQueue.KIND_EVENT_STATUS,
                                        "确认「${shortTitle(e)}」",
                                        JSONObject().put("eventId", e.id)
                                            .put("status", "confirmed"),
                                    )
                                }.onSuccess {
                                    done = updated.copy(status = "confirmed")
                                    confirmed = true
                                    OpQueue.kick(ctx)
                                }
                            }
                            Toast.makeText(
                                ctx,
                                if (confirmed) "改好了，也已确认" else "改好了",
                                Toast.LENGTH_SHORT,
                            ).show()
                            if (dlg.isShowing) dlg.dismiss()
                            onSaved(done)
                        }
                        .onFailure { err ->
                            saving = false
                            pos.isEnabled = true
                            pos.text = "保存修改"
                            // 🔴 失败不关窗：已经打的字都还在，改一下就能再存
                            b.tvEditError.text = "没改成：${err.message ?: "未知原因"}"
                            b.tvEditError.visibility = View.VISIBLE
                        }
                }
            }
        }

        dlg.show()
        clampHeight(b.scrollEdit, ctx)
    }

    private fun shortTitle(e: MemoirEvent): String {
        val s = e.summary.ifBlank { e.content }.trim()
        if (s.isBlank()) return "这件事"
        val cut = s.indexOfFirst { it == '，' || it == '。' || it == '；' || it == '、' || it == '！' || it == '？' }
        val head = if (cut in 1..18) s.substring(0, cut) else s.take(18)
        return if (head.length < s.length) "$head…" else head
    }

    private fun clampHeight(sv: ScrollView, ctx: Context) {
        sv.post {
            val maxH = (ctx.resources.displayMetrics.heightPixels * 0.58f).toInt()
            if (sv.height > maxH) {
                sv.layoutParams = sv.layoutParams.also { it.height = maxH }
            }
        }
    }
}
