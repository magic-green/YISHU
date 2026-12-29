package com.yishu.memoir.util

import android.graphics.Typeface

/**
 * 阅读器字体清单（2026-12-02 owner：「字体现在是宋体和黑体，增加几个常见字体选择」）。
 *
 * 🔴 只列出**这台机器真的有**的字体。
 * Android 的 Typeface.create() 对不存在的字体名不会报错，会悄悄回退成默认字体。
 * 如果照着清单全列出来，用户选了「楷体」看到的还是黑体，会以为是 APP 坏了。
 * 所以这里先探测再上架：探不到的就不给选。
 *
 * 宋体（serif）和黑体（sans-serif）是 AOSP 保底带的，永远在。
 * 楷体、仿宋要看 ROM——国产手机一般有，原生/类原生通常没有。
 *
 * 老版本只存过 "kai" / "hei" 两个值，其中 "kai" 实际渲染的是 SERIF（宋体），
 * 标签写的「楷体（衬线）」是错的。这里做一次迁移，见 normalize()。
 */
object ReaderFont {

    data class Item(val key: String, val label: String, val family: String)

    private val CANDIDATES = listOf(
        Item("song", "宋体", "serif"),
        Item("hei", "黑体", "sans-serif"),
        Item("kai", "楷体", "kaiti"),
        Item("fang", "仿宋", "fangsong"),
        Item("light", "细黑", "sans-serif-light"),
        Item("mono", "等宽", "monospace"),
    )

    /** 老键值 → 新键值。kai 当年就是 serif，所以落到 song。 */
    private val LEGACY = mapOf("kai" to "song", "hei" to "hei")

    /** 用一个一定不存在的名字取一次，它就是「回退值」本身 */
    private fun fallback(): Typeface =
        Typeface.create("__jsai_no_such_family__", Typeface.NORMAL)

    private fun exists(family: String): Boolean {
        // sans-serif 就是默认族，探不出来，直接算有
        if (family == "sans-serif") return true
        return Typeface.create(family, Typeface.NORMAL) != fallback()
    }

    /** 这台机器能用的字体，按 CANDIDATES 的顺序 */
    fun available(): List<Item> = CANDIDATES.filter { exists(it.family) }

    fun normalize(key: String?): String {
        val k = key ?: "song"
        return LEGACY[k] ?: k
    }

    fun byKey(key: String?): Item {
        val k = normalize(key)
        return available().firstOrNull { it.key == k }
            ?: available().firstOrNull { it.key == "song" }
            ?: Item("hei", "黑体", "sans-serif")
    }

    fun typeface(key: String?, style: Int = Typeface.NORMAL): Typeface =
        Typeface.create(byKey(key).family, style)

    fun label(key: String?): String = byKey(key).label
}
