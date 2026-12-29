package com.yishu.memoir

import android.content.Context

/**
 * APP 本地配置。
 *
 * 支持多账号：同一台设备可换账号登录，凭证（token）决定数据归属，
 * pair_id 只是默认值，后端会按凭证强制覆盖。
 *
 * 默认服务器地址来自 BuildConfig.MEMOIR_BASE_URL（可在 app/build.gradle 中修改，
 * 或直接在登录页 / 设置页填写自己的服务地址）。
 */
object Config {

    private const val PREF = "memoir_cfg"
    private const val K_BASE = "base_url"
    private const val K_PAIR = "pair_id"
    private const val K_TOKEN = "token"
    private const val K_USER = "username"
    private const val K_LAST_USER = "last_username"
    private const val K_PRIVACY_OK = "privacy_ok"
    private const val K_UPDATE_SEEN = "update_seen_code"

    private fun sp(c: Context) = c.getSharedPreferences(PREF, Context.MODE_PRIVATE)

    /**
     * 地址容错：缺 scheme 时按主机判断补 https/http，去空格（含全角空格）去尾斜杠。
     * 例如 `example.com` → `https://example.com`，`192.168.x.x:8001` → `http://192.168.x.x:8001`。
     */
    fun normalizeBaseUrl(raw: String?): String {
        val fallback = BuildConfig.MEMOIR_BASE_URL.trim().trimEnd('/')
        var s = (raw ?: "").trim().replace(" ", "").replace("\u3000", "")
        if (s.isEmpty()) return fallback
        if (!s.contains("://")) {
            val host = s.substringBefore('/')
            val isLocal = host.startsWith("localhost") || host.startsWith("127.") ||
                host.startsWith("10.") || host.startsWith("192.168.") || host.startsWith("172.16.") ||
                Regex("^\\d{1,3}(\\.\\d{1,3}){3}(:\\d+)?$").matches(host)
            s = (if (isLocal) "http://" else "https://") + s
        }
        if (!s.startsWith("http://") && !s.startsWith("https://")) {
            s = "https://" + s.substringAfter("://")
        }
        return s.trimEnd('/')
    }

    /** 登录时尝试的服务器地址：已保存地址 → 默认地址。 */
    fun loginBaseCandidates(c: Context): List<String> {
        val cur = baseUrl(c)
        val pub = normalizeBaseUrl(BuildConfig.MEMOIR_BASE_URL)
        return listOf(cur, pub).map { normalizeBaseUrl(it) }.distinct()
    }

    /** 当前地址连不上时的备用线路：默认地址（与当前不同才返回）。 */
    fun fallbackBase(c: Context, current: String): String? {
        val cur = normalizeBaseUrl(current)
        val pub = normalizeBaseUrl(BuildConfig.MEMOIR_BASE_URL)
        return if (pub != cur) pub else null
    }

    fun baseUrl(c: Context): String {
        val default = normalizeBaseUrl(BuildConfig.MEMOIR_BASE_URL)
        val stored = sp(c).getString(K_BASE, null)
        if (stored.isNullOrBlank()) return default
        val fixed = normalizeBaseUrl(stored)
        if (fixed != stored) sp(c).edit().putString(K_BASE, fixed).apply()
        return fixed
    }

    fun pairId(c: Context): String =
        sp(c).getString(K_PAIR, null) ?: BuildConfig.MEMOIR_PAIR_ID

    fun token(c: Context): String =
        sp(c).getString(K_TOKEN, null) ?: BuildConfig.MEMOIR_TOKEN

    fun user(c: Context): String = sp(c).getString(K_USER, "") ?: ""

    /** 登录成功后保存整套会话（地址先规范化）。 */
    fun saveSession(c: Context, baseUrl: String, username: String, token: String, pairId: String) {
        sp(c).edit()
            .putString(K_BASE, normalizeBaseUrl(baseUrl))
            .putString(K_USER, username.trim())
            .putString(K_LAST_USER, username.trim())
            .putString(K_TOKEN, token.trim())
            .putString(K_PAIR, pairId.trim())
            .apply()
        com.yishu.memoir.util.AuthGuard.onLoggedIn(c)
    }

    /** 上次登录过的账号（退出后仍记住，方便再登录）。 */
    fun lastUser(c: Context): String = sp(c).getString(K_LAST_USER, "") ?: ""

    /** 隐私说明是否已确认（首次启动必须看一次）。 */
    fun privacyAccepted(c: Context): Boolean = sp(c).getBoolean(K_PRIVACY_OK, false)
    fun setPrivacyAccepted(c: Context) {
        sp(c).edit().putBoolean(K_PRIVACY_OK, true).apply()
    }

    /** 已提示过的新版本号（同一版本不重复弹）。 */
    fun updateSeenCode(c: Context): Int = sp(c).getInt(K_UPDATE_SEEN, 0)
    fun setUpdateSeenCode(c: Context, code: Int) {
        sp(c).edit().putInt(K_UPDATE_SEEN, code).apply()
    }

    /** 登录页可以改服务器地址，但不影响当前会话。 */
    fun saveBaseUrl(c: Context, baseUrl: String) {
        sp(c).edit().putString(K_BASE, normalizeBaseUrl(baseUrl)).apply()
    }

    /** 兼容旧的手工设置页。 */
    fun save(c: Context, baseUrl: String, pairId: String, token: String) {
        sp(c).edit()
            .putString(K_BASE, normalizeBaseUrl(baseUrl))
            .putString(K_PAIR, pairId.trim())
            .putString(K_TOKEN, token.trim())
            .apply()
    }

    /** 退出登录：只清会话，不清服务器地址（下次不用重填）。 */
    fun clearSession(c: Context) {
        val last = user(c)
        val e = sp(c).edit()
            .remove(K_USER)
            .remove(K_TOKEN)
            .remove(K_PAIR)
        if (last.isNotBlank()) e.putString(K_LAST_USER, last)
        e.apply()
    }

    /** 没有凭证时不能上传，也拉不到数据。 */
    fun isConfigured(c: Context): Boolean = token(c).isNotBlank()

    fun isLoggedIn(c: Context): Boolean = isConfigured(c) && user(c).isNotBlank()
}
