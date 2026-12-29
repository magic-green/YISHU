package com.yishu.memoir.settings

import android.content.ClipData
import com.yishu.memoir.util.FontScale
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.view.View
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.yishu.memoir.App
import com.yishu.memoir.BuildConfig
import com.yishu.memoir.Config
import com.yishu.memoir.R
import com.yishu.memoir.auth.LoginActivity
import com.yishu.memoir.databinding.ActivitySettingsBinding
import com.yishu.memoir.net.Api
import com.yishu.memoir.util.AppLog
import kotlinx.coroutines.launch

/**
 * 设置页：连接参数 + 账号（可选）。
 *
 * 录音是纯本地功能，装好即可用；登录只是为了让录音能上传、能查看云端回忆。
 * 未登录时录音照常存手机，登录后再自动补传，绝不因登录挡住录音。
 */
class SettingsActivity : AppCompatActivity() {

    override fun attachBaseContext(newBase: Context) {
        super.attachBaseContext(FontScale.wrap(newBase))
    }

    private lateinit var b: ActivitySettingsBinding

    /** 登录成功后回设置页刷新账号卡 */
    private val loginLauncher =
        registerForActivityResult(ActivityResultContracts.StartActivityForResult()) {
            renderAccount()
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        b = ActivitySettingsBinding.inflate(layoutInflater)
        setContentView(b.root)
        FontScale.relax(b.root)
        supportActionBar?.setDisplayHomeAsUpEnabled(true)
        title = getString(R.string.settings_title)

        // 版本号单一事实源：build.gradle 的 versionName，经 BuildConfig 注入
        b.tvVersion.text = getString(R.string.settings_version, BuildConfig.VERSION_NAME)

        // 大字体（老人模式）：切换后重建本页；返回主界面时 MainActivity.onResume 也会自动重建
        b.swLargeFont.isChecked = FontScale.isLarge(this)
        b.swLargeFont.setOnCheckedChangeListener { _, checked ->
            if (checked != FontScale.isLarge(this)) {
                FontScale.setLarge(this, checked)
                recreate()
            }
        }

        b.btnLoginEntry.setOnClickListener {
            loginLauncher.launch(Intent(this, LoginActivity::class.java))
        }
        b.btnLogout.setOnClickListener { confirmLogout() }

        // 地址永远有值（默认公网，且会自动补 https://），用户不用自己填
        b.etBaseUrl.setText(Config.baseUrl(this))
        b.etPairId.setText(Config.pairId(this))
        b.etToken.setText(Config.token(this))
        // 未登录时这两项本来就是空的，给个提示免得以为「设置没填完」
        if (Config.token(this).isBlank()) b.etToken.hint = getString(R.string.settings_auto_filled)
        if (Config.pairId(this).isBlank()) b.etPairId.hint = getString(R.string.settings_auto_filled)

        b.btnSave.setOnClickListener { save() }
        b.btnTest.setOnClickListener { test() }
        b.btnExportLog.setOnClickListener { showLog() }
        b.btnSyncCenter.setOnClickListener {
            startActivity(Intent(this, SyncActivity::class.java))
        }
        // 高级设置默认收起；未登录或用了非公网地址（如局域网排障）时自动展开
        val baseDefault = Config.normalizeBaseUrl(BuildConfig.MEMOIR_BASE_URL)
        renderAdvanced(!Config.isLoggedIn(this) || Config.baseUrl(this) != baseDefault)
        b.btnToggleAdvanced.setOnClickListener {
            renderAdvanced(b.llAdvancedSettings.visibility != View.VISIBLE)
        }

        renderAccount()
    }

    override fun onResume() {
        super.onResume()
        renderAccount()
    }

    private fun renderAdvanced(open: Boolean) {
        b.llAdvancedSettings.visibility = if (open) View.VISIBLE else View.GONE
        b.btnToggleAdvanced.text = if (open) "高级设置 · 服务器与凭证  ▴"
        else "高级设置 · 服务器与凭证  ▾"
    }

    /** 账号卡：登录态显示账号 + 退出；未登录显示「登录/注册」，并说明录音不受影响。 */
    private fun renderAccount() {
        val user = Config.user(this)
        val logged = Config.isLoggedIn(this)
        if (logged) {
            b.tvAccountName.text = user
            b.tvAccountSub.text = getString(R.string.settings_logged_in_sub)
            b.tvAccountAvatar.text = user.take(1).uppercase()
            b.btnLoginEntry.visibility = View.GONE
            b.btnLogout.visibility = View.VISIBLE
        } else {
            b.tvAccountName.text = getString(R.string.settings_profile_guest)
            b.tvAccountSub.text = getString(R.string.settings_profile_guest_sub)
            b.tvAccountAvatar.text = "述"
            b.btnLoginEntry.visibility = View.VISIBLE
            b.btnLogout.visibility = View.GONE
        }
    }

    private fun save() {
        // 保存前先规范化（少写 https:// 也能用），并把修正结果回显，
        // 让用户看到「地址已经被填成完整格式」，而不是存进去一个连不上的字符串。
        val fixed = Config.normalizeBaseUrl(b.etBaseUrl.text.toString())
        Config.save(
            this,
            fixed,
            b.etPairId.text.toString(),
            b.etToken.text.toString(),
        )
        b.etBaseUrl.setText(fixed)
        renderAccount()
        showResult(getString(R.string.settings_saved), true)
    }

    private fun test() {
        val base = Config.normalizeBaseUrl(b.etBaseUrl.text.toString())
        val token = b.etToken.text.toString().trim()
        if (base.isBlank()) {
            showResult("先填服务器地址", false)
            return
        }
        b.etBaseUrl.setText(base)
        showResult("正在连接…", true)
        b.btnTest.isEnabled = false
        lifecycleScope.launch {
            Api(this@SettingsActivity).probe(base, token).onSuccess { p ->
                val who = p.app?.userName?.ifBlank { "未知" } ?: "未知"
                showResult(
                    getString(R.string.settings_test_ok, who, p.usage.recordings), true
                )
            }.onFailure { e ->
                showResult(getString(R.string.settings_test_fail, e.message ?: "未知错误"), false)
            }
            b.btnTest.isEnabled = true
        }
    }

    private fun showResult(msg: String, ok: Boolean) {
        b.tvResult.text = msg
        b.tvResult.visibility = View.VISIBLE
        b.tvResult.setTextColor(
            ContextCompat.getColor(this, if (ok) R.color.success else R.color.warm_red)
        )
    }

    /**
     * 查看 / 导出运行日志：录音、上传请求/响应/失败、崩溃全链路都在 app.log。
     * 手机上直接看最近 150 行，「复制全部」把完整日志放进剪贴板，不用连电脑 adb pull。
     */
    private fun showLog() {
        val full = AppLog.readAll()
        val lines = full.lines()
        val shown = if (lines.size > 150) lines.takeLast(150).joinToString("\n") else full
        val tv = TextView(this).apply {
            text = shown
            textSize = 11f
            setTextColor(ContextCompat.getColor(this@SettingsActivity, R.color.text_primary))
            setPadding(24, 16, 24, 16)
        }
        val sv = ScrollView(this).apply { addView(tv) }
        AlertDialog.Builder(this)
            .setTitle("运行日志（共 ${lines.size} 行，显示最近 ${if (lines.size > 150) 150 else lines.size} 行）")
            .setView(sv)
            .setNegativeButton("关闭", null)
            .setPositiveButton("复制全部") { _, _ ->
                val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("MEMOIR运行日志", full))
                Toast.makeText(this, "日志已复制（${full.length} 字）", Toast.LENGTH_SHORT).show()
            }
            // A11：一键把日志传回后台（按登录账号归属，管理员可按 pair 查）
            .setNeutralButton("上传给管理员") { _, _ ->
                if (!Config.isConfigured(this)) {
                    Toast.makeText(this, "登录后才能上传日志", Toast.LENGTH_SHORT).show()
                } else {
                    Toast.makeText(this, "正在上传日志…", Toast.LENGTH_SHORT).show()
                    App.instance.uploadScope.launch {
                        val r = Api(applicationContext).uploadLog(full)
                        runOnUiThread {
                            Toast.makeText(
                                this@SettingsActivity,
                                if (r.isSuccess) "日志已上传，管理员可以查看"
                                else "上传失败：${r.exceptionOrNull()?.message ?: "未知原因"}",
                                Toast.LENGTH_LONG
                            ).show()
                        }
                    }
                }
            }
            .show()
    }

    /** 退出登录只清凭证，留在设置页 —— 录音随时可用，不会被迫去登录。 */
    private fun confirmLogout() {
        AlertDialog.Builder(this)
            .setTitle(R.string.settings_logout)
            .setMessage(R.string.settings_logout_confirm)
            .setNegativeButton(R.string.settings_logout_cancel, null)
            .setPositiveButton(R.string.settings_logout_ok) { _, _ ->
                Config.clearSession(this)
                b.etToken.setText("")
                renderAccount()
                showResult("已退出。录音照常可用，登录后会补传未上传的录音", true)
            }
            .show()
    }

    override fun onSupportNavigateUp(): Boolean {
        finish()
        return true
    }
}
