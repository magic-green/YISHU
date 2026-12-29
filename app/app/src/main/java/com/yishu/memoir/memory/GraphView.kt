package com.yishu.memoir.memory

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.PointF
import android.util.AttributeSet
import android.view.MotionEvent
import android.view.ScaleGestureDetector
import android.view.View
import androidx.core.content.ContextCompat
import com.yishu.memoir.R
import com.yishu.memoir.net.GraphEdge
import com.yishu.memoir.net.GraphNode
import com.yishu.memoir.net.MemoirGraph
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * 记忆图谱：力导向布局 + 双指缩放 + 单指拖拽 + 点击看关系。
 *
 * 为什么从「圆周均布」改成力导向：
 *   圆周布局只能回答"一共有几个人"，看不出**结构**——
 *   谁是核心、谁是边缘、哪几个人总凑在一起。而回忆录真正要给人看的就是这个结构。
 *   代价是布局会随数据变化而变，所以加了缩放和平移，让老人能自己把图"摆舒服"。
 *
 * 交互取舍：
 *   - 双指缩放（ScaleGestureDetector），单指拖拽平移，点节点选中并高亮邻居
 *   - 点击热区放大到 44dp：老人手指点不准小圆点
 *   - 布局只在 setData / 尺寸变化时算一次，不在 onDraw 里跑物理（否则拖动会卡）
 */
class GraphView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
) : View(context, attrs) {

    private var nodes: List<GraphNode> = emptyList()
    private var edges: List<GraphEdge> = emptyList()
    private val pos = HashMap<String, PointF>()
    private var selectedId: String? = null

    // 相机：screen = world * scale + (camX, camY)
    private var scale = 1f
    private var camX = 0f
    private var camY = 0f
    private var fitScale = 1f
    private var laidOut = false

    /** 选中回调：人名 + 常一起出现的人 */
    var onSelect: ((String?, List<String>) -> Unit)? = null

    private val edgePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
    }
    private val nodePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.FILL }
    private val ringPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        textAlign = Paint.Align.CENTER
        color = ContextCompat.getColor(context, R.color.text_primary)
    }

    private val cNode = ContextCompat.getColor(context, R.color.graph_node)
    private val cNodeDim = ContextCompat.getColor(context, R.color.graph_node_dim)
    private val cEdge = ContextCompat.getColor(context, R.color.graph_edge)
    private val cPrimary = ContextCompat.getColor(context, R.color.warm_primary)
    private val cEgo = ContextCompat.getColor(context, R.color.graph_ego)

    private val chapterColors = intArrayOf(
        ContextCompat.getColor(context, R.color.chapter_1),
        ContextCompat.getColor(context, R.color.chapter_2),
        ContextCompat.getColor(context, R.color.chapter_3),
        ContextCompat.getColor(context, R.color.chapter_4),
        ContextCompat.getColor(context, R.color.chapter_5),
        ContextCompat.getColor(context, R.color.chapter_6),
    )
    private val chapterIndex = HashMap<String, Int>()

    private fun dp(v: Float): Float = v * resources.displayMetrics.density

    private val scaleDetector = ScaleGestureDetector(context,
        object : ScaleGestureDetector.SimpleOnScaleGestureListener() {
            override fun onScale(detector: ScaleGestureDetector): Boolean {
                val target = (scale * detector.scaleFactor).coerceIn(fitScale * 0.5f, fitScale * 5f)
                val k = target / scale
                // 以双指中心为锚点缩放，否则会"越缩越跑"
                camX = detector.focusX - (detector.focusX - camX) * k
                camY = detector.focusY - (detector.focusY - camY) * k
                scale = target
                invalidate()
                return true
            }
        })

    fun setData(g: MemoirGraph) {
        nodes = g.nodes
        edges = g.edges
        selectedId = null
        chapterIndex.clear()
        nodes.forEach { n ->
            val ch = n.chapters.firstOrNull()
            if (ch != null && !chapterIndex.containsKey(ch)) {
                chapterIndex[ch] = chapterIndex.size % chapterColors.size
            }
        }
        laidOut = false
        ensureLayout()
        invalidate()
    }

    fun clearSelection() {
        selectedId = null
        onSelect?.invoke(null, emptyList())
        invalidate()
    }

    // ── 力导向布局（世界坐标，原点居中）─────────────────────────
    private fun ensureLayout() {
        if (laidOut || nodes.isEmpty() || width == 0 || height == 0) return
        computeLayout()
        fitToView()
        laidOut = true
    }

    private fun computeLayout() {
        pos.clear()
        val n = nodes.size
        if (n == 0) return

        val px = FloatArray(n)
        val py = FloatArray(n)
        val vx = FloatArray(n)
        val vy = FloatArray(n)
        val indexOf = HashMap<String, Int>(n)
        nodes.forEachIndexed { i, node -> indexOf[node.id] = i }

        // 初始撒在圆上；ego 放原点
        val radius = 110f * sqrt(n.toFloat())
        nodes.forEachIndexed { i, node ->
            if (node.ego) {
                px[i] = 0f; py[i] = 0f
            } else {
                val a = (2.0 * Math.PI * i / n).toFloat()
                px[i] = cos(a) * radius
                py[i] = sin(a) * radius
            }
        }

        val idealLen = 130f
        val repulse = idealLen * idealLen * 2.4f
        var alpha = 1f
        repeat(420) {
            // 斥力
            for (i in 0 until n) {
                for (j in i + 1 until n) {
                    var dx = px[j] - px[i]
                    var dy = py[j] - py[i]
                    var d2 = dx * dx + dy * dy
                    if (d2 < 1f) {
                        dx = (Math.random().toFloat() - 0.5f)
                        dy = (Math.random().toFloat() - 0.5f)
                        d2 = 1f
                    }
                    val d = sqrt(d2)
                    val f = repulse / d2
                    val fx = dx / d * f
                    val fy = dy / d * f
                    vx[i] -= fx; vy[i] -= fy
                    vx[j] += fx; vy[j] += fy
                }
            }
            // 引力（沿边，越粗越近）
            edges.forEach { e ->
                val a = indexOf[e.source] ?: return@forEach
                val b = indexOf[e.target] ?: return@forEach
                if (a == b) return@forEach
                val dx = px[b] - px[a]
                val dy = py[b] - py[a]
                val d = max(1f, hypot(dx, dy))
                val target = if (nodes[a].ego || nodes[b].ego) idealLen * 1.35f else idealLen
                val strength = 0.012f * min(3f, max(1f, e.weight.toFloat()))
                val f = (d - target) * strength
                val fx = dx / d * f
                val fy = dy / d * f
                vx[a] += fx; vy[a] += fy
                vx[b] -= fx; vy[b] -= fy
            }
            // 向心 + 积分
            for (i in 0 until n) {
                vx[i] -= px[i] * 0.004f
                vy[i] -= py[i] * 0.004f
                vx[i] *= 0.86f; vy[i] *= 0.86f
                px[i] += vx[i] * alpha
                py[i] += vy[i] * alpha
            }
            alpha = (alpha * 0.985f).coerceAtLeast(0.25f)
        }

        nodes.forEachIndexed { i, node -> pos[node.id] = PointF(px[i], py[i]) }
    }

    private fun nodesRadius(n: GraphNode): Float {
        val base = dp(11f + sqrt(max(1, n.eventCount).toFloat()) * 4.4f)
        return if (n.ego) base + dp(4f) else base
    }

    private fun fitToView() {
        if (pos.isEmpty() || width == 0 || height == 0) return
        var minX = Float.MAX_VALUE; var maxX = -Float.MAX_VALUE
        var minY = Float.MAX_VALUE; var maxY = -Float.MAX_VALUE
        pos.forEach { (_, p) ->
            minX = min(minX, p.x); maxX = max(maxX, p.x)
            minY = min(minY, p.y); maxY = max(maxY, p.y)
        }
        val pad = dp(56f)
        val w = max(1f, maxX - minX)
        val h = max(1f, maxY - minY)
        val s = min((width - pad * 2) / w, (height - pad * 2) / h).coerceIn(0.25f, 3.2f)
        fitScale = s
        scale = s
        camX = width / 2f - (minX + maxX) / 2f * s
        camY = height / 2f - (minY + maxY) / 2f * s
    }

    private fun toScreen(p: PointF) = PointF(p.x * scale + camX, p.y * scale + camY)

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        super.onSizeChanged(w, h, oldw, oldh)
        if (oldw != w || oldh != h) laidOut = false
        ensureLayout()
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        ensureLayout()
        if (nodes.isEmpty()) return

        val maxW = (edges.maxOfOrNull { it.weight } ?: 1).coerceAtLeast(1)
        val neighbors = selectedId?.let { neighborsOf(it) } ?: emptySet()

        // 1. 边
        edges.forEach { e ->
            val p1w = pos[e.source] ?: return@forEach
            val p2w = pos[e.target] ?: return@forEach
            val p1 = toScreen(p1w)
            val p2 = toScreen(p2w)
            val t = e.weight.toFloat() / maxW
            val related = selectedId == null || selectedId == e.source || selectedId == e.target

            edgePaint.color = if (selectedId != null && related) cPrimary else cEdge
            edgePaint.alpha = when {
                selectedId == null -> (80 + 110 * t).toInt().coerceIn(50, 190)
                related -> 220
                else -> 35
            }
            edgePaint.strokeWidth = dp(1.2f + 2.6f * t) * min(1.6f, max(0.7f, scale))
            canvas.drawLine(p1.x, p1.y, p2.x, p2.y, edgePaint)
        }

        // 2. 节点
        nodes.forEach { n ->
            val pw = pos[n.id] ?: return@forEach
            val p = toScreen(pw)
            val isSel = n.id == selectedId
            val dim = selectedId != null && !isSel && !neighbors.contains(n.id)
            val r = nodesRadius(n) * scale * if (isSel) 1.15f else 1f

            val color = when {
                n.ego -> cEgo
                dim -> cNodeDim
                else -> {
                    val ch = n.chapters.firstOrNull()
                    if (ch != null) chapterColors[chapterIndex[ch] ?: 0] else cNode
                }
            }
            nodePaint.color = color
            nodePaint.alpha = if (dim) 110 else 255
            canvas.drawCircle(p.x, p.y, r, nodePaint)

            if (n.ego || isSel) {
                ringPaint.color = if (n.ego) cEgo else cPrimary
                ringPaint.alpha = if (isSel) 140 else 90
                ringPaint.strokeWidth = dp(2.5f)
                canvas.drawCircle(p.x, p.y, r + dp(4f), ringPaint)
            }

            textPaint.textSize = dp(14f) * min(1.5f, max(0.85f, scale))
            textPaint.alpha = if (dim) 90 else 255
            textPaint.isFakeBoldText = n.ego || isSel
            val name = if (n.name.length > 8) n.name.take(8) else n.name
            canvas.drawText(name, p.x, p.y + r + textPaint.textSize + dp(4f), textPaint)
            textPaint.isFakeBoldText = false
        }
    }

    private fun neighborsOf(id: String): Set<String> {
        val s = HashSet<String>()
        edges.forEach {
            if (it.source == id) s.add(it.target)
            if (it.target == id) s.add(it.source)
        }
        return s
    }

    // ── 触摸：缩放 / 平移 / 点击 ────────────────────────────────
    private var downX = 0f
    private var downY = 0f
    private var lastX = 0f
    private var lastY = 0f
    private var dragging = false
    private var downAt = 0L

    override fun onTouchEvent(event: MotionEvent): Boolean {
        scaleDetector.onTouchEvent(event)
        if (scaleDetector.isInProgress) {
            dragging = false
            return true
        }
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                downX = event.x; downY = event.y
                lastX = event.x; lastY = event.y
                dragging = false
                downAt = System.currentTimeMillis()
            }
            MotionEvent.ACTION_MOVE -> {
                if (event.pointerCount > 1) return true
                val dx = event.x - lastX
                val dy = event.y - lastY
                if (!dragging && hypot(event.x - downX, event.y - downY) > dp(8f)) dragging = true
                if (dragging) {
                    camX += dx; camY += dy
                    lastX = event.x; lastY = event.y
                    invalidate()
                }
            }
            MotionEvent.ACTION_UP -> {
                val quick = System.currentTimeMillis() - downAt < 350
                if (!dragging && quick) handleTap(event.x, event.y)
            }
        }
        return true
    }

    private fun handleTap(x: Float, y: Float) {
        if (nodes.isEmpty()) return
        val hitR = dp(44f)
        var best: GraphNode? = null
        var bestD = Float.MAX_VALUE
        nodes.forEach { n ->
            val p = pos[n.id]?.let { toScreen(it) } ?: return@forEach
            val d = hypot(x - p.x, y - p.y)
            if (d < hitR && d < bestD) {
                bestD = d
                best = n
            }
        }
        val hit = best
        if (hit == null) {
            clearSelection()
            return
        }
        selectedId = if (selectedId == hit.id) null else hit.id
        if (selectedId == null) {
            onSelect?.invoke(null, emptyList())
        } else {
            val related = edges
                .filter { it.source == hit.id || it.target == hit.id }
                .sortedByDescending { it.weight }
                .mapNotNull { e ->
                    val other = if (e.source == hit.id) e.target else e.source
                    nodes.firstOrNull { it.id == other }?.name
                }
            onSelect?.invoke(hit.name, related)
        }
        invalidate()
    }
}
