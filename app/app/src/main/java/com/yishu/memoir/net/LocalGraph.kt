package com.yishu.memoir.net

/**
 * 用手机上存的事件，在本地算出一张人物关系图。
 *
 * 为什么要在手机里自己画：原来图谱页只有「服务端 /graph 算好的一张图」这一个来源，
 * 服务端一次没成功过（网络、门禁、接口还没重启都可能），手机里就没存下任何图谱，
 * 于是一进图谱页只剩一行「服务器出错了」。但事件本身是存在手机里的
 * （timeline_recent 那份），人名、年份、人生阶段全都有 —— 图完全能自己算。
 *
 * 口径刻意跟后端 memoir/graph.py 对齐：
 *   - 中心节点永远是「我」（ego），边「我—某人」权重 = 此人出现在多少件事里
 *   - 两个人在同一件事里同时出现 → 加一条「人—人」的边，权重 = 共现次数
 *   - 节点大小看 eventCount，节点颜色看出现过的 chapter
 * 所以本地图和联网后的图长得一致，切换时不会突然变成另一张。
 */
object LocalGraph {

    const val EGO_ID = "__ego__"

    fun build(events: List<MemoirEvent>, egoName: String = "我"): MemoirGraph? {
        // 作废的事件不算进图里，否则删过的事还会留在人身上
        val live = events.filter { !it.isArchived }
        if (live.isEmpty()) return null

        // 人名 → 聚合信息。后端人物名已归一（张三 / 老张 是不同人），这里只按名字合并
        class Acc {
            var count = 0
            var firstYear: Int? = null
            val chapters = LinkedHashSet<String>()
        }

        val acc = LinkedHashMap<String, Acc>()
        val pairWeight = LinkedHashMap<String, Int>()   // "甲\u0000乙" -> 共现次数

        live.forEach { ev ->
            // 同一个人在同一件事里被写两遍也只算一次
            val names = ev.people.map { it.trim() }.filter { it.isNotEmpty() }.distinct()
            names.forEach { name ->
                val a = acc.getOrPut(name) { Acc() }
                a.count += 1
                val y = ev.yearStart
                if (y != null && (a.firstYear == null || y < a.firstYear!!)) a.firstYear = y
                val ch = ev.chapter.trim()
                if (ch.isNotEmpty()) a.chapters.add(ch)
            }
            // 共现：让「老伴」和「儿子」之间有线，一眼看出谁跟谁一起出现在同一段往事里
            val sorted = names.sorted()
            for (i in sorted.indices) {
                for (j in i + 1 until sorted.size) {
                    val key = sorted[i] + "\u0000" + sorted[j]
                    pairWeight[key] = (pairWeight[key] ?: 0) + 1
                }
            }
        }

        if (acc.isEmpty()) {
            // 一件事都没提到人：只留一个大「我」，也比报错强
            return MemoirGraph(
                nodes = listOf(GraphNode(EGO_ID, egoName, "", null, live.size, ego = true)),
                edges = emptyList(),
                events = live.size,
                yearMin = live.mapNotNull { it.yearStart }.minOrNull(),
                yearMax = live.mapNotNull { it.yearStart }.maxOrNull(),
            )
        }

        val nodes = ArrayList<GraphNode>(acc.size + 1)
        nodes.add(GraphNode(EGO_ID, egoName, "", null, live.size, ego = true))
        acc.forEach { (name, a) ->
            nodes.add(
                GraphNode(
                    id = "p_" + name,
                    name = name,
                    relation = "",
                    firstSeenYear = a.firstYear,
                    eventCount = a.count,
                    ego = false,
                    chapters = a.chapters.toList(),
                )
            )
        }

        val edges = ArrayList<GraphEdge>(acc.size + pairWeight.size)
        acc.forEach { (name, a) ->
            edges.add(GraphEdge(EGO_ID, "p_" + name, a.count))
        }
        pairWeight.forEach { (key, w) ->
            val parts = key.split("\u0000")
            if (parts.size == 2) edges.add(GraphEdge("p_" + parts[0], "p_" + parts[1], w))
        }

        val years = live.mapNotNull { it.yearStart }
        return MemoirGraph(
            nodes = nodes,
            edges = edges,
            events = live.size,
            yearMin = years.minOrNull(),
            yearMax = years.maxOrNull(),
        )
    }

    /** 从事件里整理出人物清单，给「人物」页断网时用（后端 /people 没成功过也不至于空白） */
    fun people(events: List<MemoirEvent>): List<Person> {
        val live = events.filter { !it.isArchived }
        class Acc {
            var count = 0
            var firstYear: Int? = null
            val chapters = LinkedHashSet<String>()
        }
        val acc = LinkedHashMap<String, Acc>()
        live.forEach { ev ->
            ev.people.map { it.trim() }.filter { it.isNotEmpty() }.distinct().forEach { name ->
                val a = acc.getOrPut(name) { Acc() }
                a.count += 1
                val y = ev.yearStart
                if (y != null && (a.firstYear == null || y < a.firstYear!!)) a.firstYear = y
                ev.chapter.trim().takeIf { it.isNotEmpty() }?.let { a.chapters.add(it) }
            }
        }
        return acc.map { (name, a) ->
            Person(
                id = "local_" + name,
                name = name,
                relation = "",
                background = a.chapters.joinToString("、"),
                firstSeenYear = a.firstYear,
                eventCount = a.count,
            )
        }.sortedByDescending { it.eventCount }
    }
}
