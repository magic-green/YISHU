package com.yishu.memoir.auth

import android.content.Context
import com.yishu.memoir.util.FontScale
import android.content.Intent
import android.os.Bundle
import android.view.View
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import com.yishu.memoir.App
import com.yishu.memoir.BuildConfig
import com.yishu.memoir.Config
import com.yishu.memoir.MainActivity
import com.yishu.memoir.R
import com.yishu.memoir.databinding.ActivityLoginBinding
import com.yishu.memoir.net.Api
import com.yishu.memoir.net.OpQueue
import com.yishu.memoir.record.UploadQueue
import kotlinx.coroutines.launch

/**
 * 登录 / 注册入口。
 * 多账号后不再有「专人专用」的隐藏凭证：账号密码换 token，token 决定数据归属。
 * 服务器地址也放在这一页，爸妈换手机时只要填同一地址 + 自己的账号即可。
 */
class LoginActivity : AppCompatActivity() {

    override fun attachBaseContext(newBase: Context) {
        super.attachBaseContext(FontScale.wrap(newBase))
    }

    private lateinit var b: ActivityLoginBinding

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        b = ActivityLoginBinding.inflate(layoutInflater)
        setContentView(b.root)
        FontScale.relax(b.root)
        supportActionBar?.hide()

        // 回填时也转小写：历史会话或系统自动填充可能改变大小写
        // A12：退出登录后仍记住上次账号
        b.etUsername.setText(Config.user(this).ifBlank { Config.lastUser(this) }.lowercase())
        b.etBaseUrl.setText(Config.baseUrl(this))

        // A12：服务器地址默认折叠；不是默认地址（例如局域网调试）时自动展开
        val isDefaultBase = Config.baseUrl(this) == Config.normalizeBaseUrl(BuildConfig.MEMOIR_BASE_URL)
        renderServerRow(expanded = !isDefaultBase)
        b.tvServerToggle.setOnClickListener {
            renderServerRow(b.tilServer.visibility != View.VISIBLE)
        }

        b.btnLogin.setOnClickListener { submit(register = false) }
        b.btnRegister.setOnClickListener { submit(register = true) }
    }

    private fun submit(register: Boolean) {
        // 用户名不区分大小写：输入法/自动填充可能改变大小写
        val username = b.etUsername.text.toString().trim().lowercase()
        val password = b.etPassword.text.toString()
        // 容错：没写 https:// 也认（用户在手机上打全前缀很麻烦）
        val base = Config.normalizeBaseUrl(b.etBaseUrl.text.toString())

        if (username.isEmpty()) { showError(getString(R.string.login_empty_user)); return }
        if (password.isEmpty()) { showError(getString(R.string.login_empty_password)); return }
        if (base.isEmpty()) { showError(getString(R.string.login_empty_server)); return }

        b.tvLoginError.visibility = View.GONE
        b.etBaseUrl.setText(base)   // 回显补全后的完整地址
        // 先落地址，Api 构造时读取它；失败也保留，方便改账号重试
        Config.saveBaseUrl(this, base)

        setBusy(true)
        lifecycleScope.launch {
            Api(this@LoginActivity).account(username, password, register)
                .onSuccess { s ->
                    val used = s.usedBase.ifBlank { base }
                    b.etBaseUrl.setText(used)
                    Config.saveSession(
                        this@LoginActivity,
                        used,
                        s.username,
                        s.token,
                        s.pairId.toString(),
                    )
                    // A7：重新登录成功 → 把之前因 401 留下的操作/录音补传
                    val appCtx = applicationContext
                    App.instance.uploadScope.launch {
                        runCatching {
                            if (OpQueue.pendingCount(appCtx) > 0) OpQueue.flush(appCtx)
                            if (UploadQueue.pending(appCtx).isNotEmpty()) UploadQueue.flush(appCtx)
                        }
                    }
                    // 回到主界面（从通知直接进来时没有来源页可回）
                    val next = Intent(this@LoginActivity, MainActivity::class.java)
                        .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                    startActivity(next)
                    setResult(RESULT_OK)
                    finish()
                }
                .onFailure { e ->
                    showError(e.message ?: "登录失败，稍后再试")
                    setBusy(false)
                }
        }
    }

    private fun renderServerRow(expanded: Boolean) {
        b.tilServer.visibility = if (expanded) View.VISIBLE else View.GONE
        b.tvServerToggle.text = getString(
            if (expanded) R.string.login_server_toggle_open else R.string.login_server_toggle
        )
    }

    /** 防重复提交：登录中锁住全部输入，避免连点建出两个账号。 */
    private fun setBusy(busy: Boolean) {
        b.btnLogin.isEnabled = !busy
        b.btnRegister.isEnabled = !busy
        b.etUsername.isEnabled = !busy
        b.etPassword.isEnabled = !busy
        b.etBaseUrl.isEnabled = !busy
        if (busy) {
            b.btnLogin.text = getString(R.string.login_busy)
            b.btnRegister.text = getString(R.string.login_busy)
        } else {
            b.btnLogin.text = getString(R.string.login_action)
            b.btnRegister.text = getString(R.string.login_register)
        }
    }

    private fun showError(msg: String) {
        b.tvLoginError.text = msg
        b.tvLoginError.visibility = View.VISIBLE
    }
}
