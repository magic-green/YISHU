package com.yishu.memoir.net

import android.content.Context
import com.yishu.memoir.App
import com.yishu.memoir.util.AppLog
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.UUID

/**
 * 操作缓冲区：手机上的写操作先记账，再慢慢往电脑上送。
 *
 * 为什么要这个东西（owner 2026-12-02 原话）：
 * 「手机上点了事件确认还是半天不动」。服务器是自己家电脑 + Cloudflare 隧道，
 * 外网延迟本来就不稳，点一下同步等一次请求，网络一慢界面就僵在那儿。
 *
 * 现在的口径：
 *   点了 → 立刻落盘排队 → 马上回一句「已记录」→ 后台自己去送
 *   送成功了 → 从队列里划掉
 *   网络不通 → 留在队列里，下次再送
 *   请求本身就不对（400/404/422）→ 判死，不再重试，在队列页里露出来给人看
 *
 * 「操作必有回应」这条不变，只是回应从「服务器说好了」变成「我记下了」。
 *
 * 🔴 两把锁，别合并：
 *   fileLock  —— 只护着读写队列文件，微秒级。**入队必须走这把，不能排在网络后面**。
 *   flushLock —— 只保证同一时刻有一轮发送在跑。
 * 早先写成一把锁，结果是 flush 发请求期间入队被卡住，用户点完还是干等，
 * 缓冲区的意义就没了。
 */
object OpQueue {

    private const val FILE = "opqueue.json"
    /** 同一条操作最多试这么多次，再多就是真有问题，别一直占着队列 */
    private const val MAX_TRIES = 12
    /** 一轮最多送这么多条，避免一次联网把队列全砸出去 */
    private const val MAX_PER_FLUSH = 40

    const val KIND_EVENT_STATUS = "event.status"
    const val KIND_EVENT_PATCH = "event.patch"
    const val KIND_EVENTS_BULK = "events.bulk"
    const val KIND_TERM_REPLACE = "term.replace"

    data class Op(
        val id: String,
        val kind: String,
        /** 给人看的一句话，队列页直接显示这个，不显示 JSON */
        val label: String,
        val payload: JSONObject,
        val createdAt: Long = System.currentTimeMillis(),
        val tries: Int = 0,
        /** 判死了：请求本身不合法，重试没意义 */
        val dead: Boolean = false,
        val lastError: String = "",
    )

    private val fileLock = Mutex()
    private val flushLock = Mutex()

    // ── 文件存取 ────────────────────────────────────────────

    private fun file(ctx: Context): File = File(ctx.filesDir, FILE)

    private fun read(ctx: Context): MutableList<Op> {
        val f = file(ctx)
        if (!f.exists()) return mutableListOf()
        return runCatching {
            val arr = JSONArray(f.readText())
            (0 until arr.length()).mapNotNull { i ->
                val o = arr.optJSONObject(i) ?: return@mapNotNull null
                Op(
                    id = o.optString("id"),
                    kind = o.optString("kind"),
                    label = o.optString("label"),
                    payload = o.optJSONObject("payload") ?: JSONObject(),
                    createdAt = o.optLong("createdAt"),
                    tries = o.optInt("tries"),
                    dead = o.optBoolean("dead"),
                    lastError = o.optString("lastError"),
                )
            }.toMutableList()
        }.getOrElse {
            // 文件坏了不能让人整个 APP 崩，也不能装作没事——记一笔，按空处理
            AppLog.i("OpQueue", "队列文件读不出来，按空处理：${it.message}")
            mutableListOf()
        }
    }

    private fun write(ctx: Context, ops: List<Op>) {
        val arr = JSONArray()
        ops.forEach { op ->
            arr.put(JSONObject().apply {
                put("id", op.id)
                put("kind", op.kind)
                put("label", op.label)
                put("payload", op.payload)
                put("createdAt", op.createdAt)
                put("tries", op.tries)
                put("dead", op.dead)
                put("lastError", op.lastError)
            })
        }
        // 先写临时文件再改名：写到一半被杀进程也不会把队列写坏
        val f = file(ctx)
        val tmp = File(ctx.filesDir, "$FILE.tmp")
        tmp.writeText(arr.toString())
        if (!tmp.renameTo(f)) {
            f.writeText(arr.toString())
            tmp.delete()
        }
    }

    // ── 入队（必须快） ──────────────────────────────────────

    /**
     * 记账。立刻返回，不等网络、不等发送轮次。
     * 调用方拿到返回就可以给用户反馈了。
     */
    suspend fun enqueue(
        ctx: Context,
        kind: String,
        label: String,
        payload: JSONObject,
    ): Op = withContext(Dispatchers.IO) {
        val op = Op(id = UUID.randomUUID().toString().take(12), kind = kind,
            label = label, payload = payload)
        fileLock.withLock {
            val ops = read(ctx)
            ops.add(op)
            write(ctx, ops)
        }
        AppLog.i("OpQueue", "入队 $kind $label")
        op
    }

    suspend fun pending(ctx: Context): List<Op> = withContext(Dispatchers.IO) {
        fileLock.withLock { read(ctx).sortedBy { it.createdAt } }
    }

    /** 队列里所有条目数（含判死的） */
    suspend fun pendingCount(ctx: Context): Int = withContext(Dispatchers.IO) {
        fileLock.withLock { read(ctx).size }
    }

    /** 还能自己送出去的条数（不含判死的）。界面上的「待提交 N」用这个。 */
    suspend fun aliveCount(ctx: Context): Int = withContext(Dispatchers.IO) {
        fileLock.withLock { read(ctx).count { !it.dead } }
    }

    suspend fun drop(ctx: Context, opId: String) = withContext(Dispatchers.IO) {
        fileLock.withLock {
            val ops = read(ctx)
            ops.removeAll { it.id == opId }
            write(ctx, ops)
        }
    }

    /** 手动重试一条已判死的操作 */
    suspend fun revive(ctx: Context, opId: String) = withContext(Dispatchers.IO) {
        fileLock.withLock {
            val ops = read(ctx)
            val i = ops.indexOfFirst { it.id == opId }
            if (i >= 0) {
                ops[i] = ops[i].copy(dead = false, tries = 0, lastError = "")
                write(ctx, ops)
            }
        }
    }

    // ── 发送 ────────────────────────────────────────────────

    /**
     * 把队列里的操作依次送出去。串行，不并发：
     * 这些操作之间有先后关系（先确认再改字段），并发打同一台家用电脑只会更容易超时。
     * 返回 (成功条数, 队列还剩条数)。
     */
    suspend fun flush(ctx: Context): Pair<Int, Int> = withContext(Dispatchers.IO) {
        // 已经有一轮在跑就别插队，直接告诉调用方现状
        if (!flushLock.tryLock()) {
            return@withContext 0 to fileLock.withLock { read(ctx).size }
        }
        try {
            var ok = 0
            var n = 0
            while (n < MAX_PER_FLUSH) {
                // 取一条出队，fileLock 只占这一下，发请求期间不占用
                val op = fileLock.withLock {
                    val ops = read(ctx)
                    val i = ops.indexOfFirst { !it.dead }
                    if (i < 0) {
                        null
                    } else {
                        val o = ops.removeAt(i)
                        write(ctx, ops)
                        o
                    }
                } ?: break
                n++

                val err = dispatch(ctx, op)
                if (err == null) {
                    ok++
                    AppLog.i("OpQueue", "送出 ${op.kind} ${op.label}")
                    continue
                }

                // 401：登录失效 —— 操作原样放回队列，不判死也不计次；
                // 提示重新登录（Api 里已发通知），登录后补送（2026-12-14 A7）
                if ((err as? ApiError)?.code == 401 ||
                    com.yishu.memoir.util.AuthGuard.isExpired(ctx)
                ) {
                    fileLock.withLock {
                        val ops = read(ctx)
                        ops.add(op)
                        write(ctx, ops)
                    }
                    AppLog.w("OpQueue", "凭证失效，暂停送出 ${op.kind}，等重新登录")
                    break
                }
                // 不是 ApiError 就是本地自己发现的毛病（参数缺了），重试没意义
                val fatal = (err as? ApiError)?.retryable != true
                val tries = op.tries + 1
                val dead = fatal || tries >= MAX_TRIES
                fileLock.withLock {
                    val ops = read(ctx)
                    ops.add(op.copy(
                        tries = tries, dead = dead,
                        lastError = (err.message ?: "未知错误").take(120),
                    ))
                    write(ctx, ops)
                }
                AppLog.i("OpQueue",
                    "没送出去 ${op.kind} 第${tries}次${if (dead) "（判死）" else ""}：${err.message}")
            }
            ok to fileLock.withLock { read(ctx).size }
        } finally {
            flushLock.unlock()
        }
    }

    /** 真正去调接口。成功返回 null，失败返回异常。 */
    private suspend fun dispatch(ctx: Context, op: Op): Throwable? {
        val api = Api(ctx)
        return when (op.kind) {
            KIND_EVENT_STATUS -> {
                val id = op.payload.optString("eventId")
                val st = op.payload.optString("status")
                if (id.isBlank() || st.isBlank()) return IllegalArgumentException("参数缺了")
                api.setEventStatus(id, st).exceptionOrNull()
            }

            KIND_EVENT_PATCH -> {
                val id = op.payload.optString("eventId")
                if (id.isBlank()) return IllegalArgumentException("参数缺了")
                val ch = op.payload.optJSONObject("changes") ?: JSONObject()
                val map = mutableMapOf<String, String>()
                ch.keys().forEach { k ->
                    // 空值不能传：后端会当成「把原话清空」
                    val v = ch.optString(k)
                    if (v.isNotEmpty()) map[k] = v
                }
                if (map.isEmpty()) return IllegalArgumentException("没有要改的字段")
                api.patchEvent(id, map).exceptionOrNull()
            }

            KIND_EVENTS_BULK -> {
                val st = op.payload.optString("status", "confirmed")
                val ids = op.payload.optJSONArray("eventIds")?.let { a ->
                    (0 until a.length()).map { a.optString(it) }
                }
                api.bulkStatus(st, ids).exceptionOrNull()
            }

            KIND_TERM_REPLACE -> {
                val old = op.payload.optString("old")
                val new = op.payload.optString("new")
                if (old.isBlank() || new.isBlank()) return IllegalArgumentException("参数缺了")
                api.termReplace(old, new).exceptionOrNull()
            }

            else -> IllegalArgumentException("不认识的操作类型 ${op.kind}")
        }
    }

    /** 入队之后顺手踢一脚，不等结果。网络通就立刻送，不通就留在队列里。 */
    fun kick(ctx: Context) {
        val app = ctx.applicationContext
        App.instance.uploadScope.launch {
            runCatching { flush(app) }
        }
    }
}
