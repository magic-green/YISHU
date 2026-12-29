package com.yishu.memoir.util

import android.content.Context
import android.content.Intent
import com.yishu.memoir.Config
import com.yishu.memoir.auth.LoginActivity

/**
 * 凭证失效兜底（2026-12-14 A7）。
 * 后端轮换/停用 token 后，接口返回 401：
 *  - 不清本地录音和待送队列（数据都在手机里）；
 *  - 发一条通知叫用户重新登录，点开直达登录页；
 *  - 队列暂停重试，避免一直撞 401 把操作标成死信。
 * 重新登录成功（Config.saveSession）自动解除并补传。
 */
object AuthGuard {
    private const val PREF = "memoir_auth"
    private const val K_EXPIRED = "expired"

    private fun sp(c: Context) = c.getSharedPreferences(PREF, Context.MODE_PRIVATE)

    fun isExpired(c: Context): Boolean = sp(c).getBoolean(K_EXPIRED, false)

    fun onUnauthorized(c: Context) {
        val app = c.applicationContext
        if (isExpired(app)) return
        sp(app).edit().putBoolean(K_EXPIRED, true).apply()
        AppLog.w("AuthGuard", "接口返回 401：凭证失效，已提示重新登录（本地录音与队列保留）")
        val tap = Intent(app, LoginActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        Notify.show(
            app, Notify.ID_AUTH, Notify.CH_EVENT,
            "登录已过期，请重新登录",
            "录音都存在手机里不会丢；重新登录后会自动补传。",
            tap
        )
    }

    fun onLoggedIn(c: Context) {
        val app = c.applicationContext
        if (isExpired(app)) {
            sp(app).edit().putBoolean(K_EXPIRED, false).apply()
            AppLog.i("AuthGuard", "重新登录成功，解除失效标记")
        }
        Notify.cancel(app, Notify.ID_AUTH)
    }
}
