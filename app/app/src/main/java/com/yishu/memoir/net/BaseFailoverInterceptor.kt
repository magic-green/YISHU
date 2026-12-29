package com.yishu.memoir.net

import android.content.Context
import com.yishu.memoir.Config
import com.yishu.memoir.util.AppLog
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.Interceptor
import okhttp3.Response
import java.io.IOException

/**
 * 网络失败自动换线路（2026-12-20）
 *
 * 现状：登录时会自动在「局域网网关 ↔ 公网隧道」之间选可用地址并保存，
 * 但登录后如果换了网络，旧地址可能一直连不上。
 * 这里在 OkHttp 层兜底：普通接口连接失败时切到备用线路重试一次，
 * 成功就把可用地址记下来，后续请求直接用新地址。
 *
 * 上传路径（/upload/）不在这里重试：上传有自己的重试队列，避免大包重复上传。
 */
class BaseFailoverInterceptor(private val ctx: Context) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val req = chain.request()
        val path = req.url.encodedPath
        try {
            return chain.proceed(req)
        } catch (e: IOException) {
            if (path.contains("/upload/") || path.contains("/account/login")) throw e
            val current = req.url.newBuilder().build().toString()
            // 以当前保存的基础地址为前缀时，替换成备用线路再试一次
            val base = com.yishu.memoir.Config.baseUrl(ctx)
            if (!current.startsWith(base)) throw e
            val alt = com.yishu.memoir.Config.fallbackBase(ctx, base) ?: throw e
            val altUrl = (alt + current.removePrefix(base)).toHttpUrlOrNull() ?: throw e
            try {
                val resp = chain.proceed(req.newBuilder().url(altUrl).build())
                if (resp.isSuccessful) {
                    AppLog.i("Api", "自动切换线路：$base → $alt（${req.url.encodedPath}）")
                    com.yishu.memoir.Config.saveBaseUrl(ctx, alt)
                }
                return resp
            } catch (e2: IOException) {
                throw e2
            }
        }
    }
}
