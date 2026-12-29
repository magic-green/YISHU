package com.yishu.memoir

import android.app.Application
import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.os.Build
import android.util.Log
import com.yishu.memoir.util.AppLog
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit

class App : Application() {

    companion object {
        lateinit var instance: App
            private set
        private const val TAG = "MemoirApp"
    }

    /**
     * 长录音上传：写超时给足（30 分钟录音约 57MB，局域网约 1 分钟内，
     * 但隧道慢时可能更久）；读超时短一些，避免卡在探测。
     */
    val http: OkHttpClient by lazy {
        OkHttpClient.Builder()
            .connectTimeout(8, TimeUnit.SECONDS)
            .readTimeout(30, TimeUnit.SECONDS)
            .writeTimeout(180, TimeUnit.SECONDS)
            .retryOnConnectionFailure(true)
            .addInterceptor(com.yishu.memoir.net.BaseFailoverInterceptor(this@App))
            .build()
    }

    /**
     * 上传专用客户端：读超时放宽到 90s。
     *
     * 为什么不能跟普通请求共用一个（2026-11-26 实测）：公网隧道上行只有百来 KB/s，
     * 一片 256KB 偶尔要 20~30s，共用 30s 读超时就变成「服务器没应答」反复失败。
     * 普通接口仍然用 30s 快速失败，别一起拖慢。
     */
    val httpUpload: OkHttpClient by lazy {
        OkHttpClient.Builder()
            .connectTimeout(10, TimeUnit.SECONDS)
            .readTimeout(90, TimeUnit.SECONDS)
            .writeTimeout(180, TimeUnit.SECONDS)
            .retryOnConnectionFailure(true)
            .addInterceptor(com.yishu.memoir.net.BaseFailoverInterceptor(this@App))
            .build()
    }

    /**
     * 上传专用协程域（2026-11-20 修）：用 Fragment 的 viewLifecycleOwner.lifecycleScope 上传，
     * 用户一切到微信/锁屏，view 销毁 → 协程被取消 → 请求断在半路、状态却留在「上传中…」。
     * 长录音本来就要传好几分钟，必须交给 application 级的域，切页面也要继续传完。
     */
    val uploadScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onCreate() {
        super.onCreate()
        instance = this
        AppLog.init(this)
        com.yishu.memoir.util.Notify.ensureChannels(this)
        com.yishu.memoir.net.SyncJobService.schedule(this)
        registerNetworkAutoUpload()
        AppLog.i("App", "===== APP 启动 v${BuildConfig.VERSION_NAME} (code ${BuildConfig.VERSION_CODE}) =====")
        installCrashHandler()
    }

    /**
     * 弱网/离线队列增强（2026-12-20）：网络恢复时立即补传待送操作与本地录音草稿，
     * 不用等下一次 15 分钟 JobScheduler，也不用用户手动点「全部上传」。
     */
    private fun registerNetworkAutoUpload() {
        try {
            val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
            cm.registerDefaultNetworkCallback(object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) {
                    uploadScope.launch {
                        try {
                            if (!Config.isConfigured(this@App)) return@launch
                            if (com.yishu.memoir.util.AuthGuard.isExpired(this@App)) return@launch
                            if (com.yishu.memoir.net.OpQueue.pendingCount(this@App) > 0) {
                                runCatching { com.yishu.memoir.net.OpQueue.flush(this@App) }
                            }
                            if (com.yishu.memoir.record.UploadQueue.pending(this@App).isNotEmpty()) {
                                runCatching { com.yishu.memoir.record.UploadQueue.flush(this@App) }
                            }
                            com.yishu.memoir.net.SyncJobService.schedule(this@App)
                        } catch (e: Exception) {
                            AppLog.w("App", "网络恢复补传异常：${e.message}")
                        }
                    }
                }
            })
        } catch (e: Exception) {
            AppLog.w("App", "注册网络恢复监听失败：${e.message}")
        }
    }

    /**
     * 未捕获异常兜底写盘：崩溃堆栈写入本地日志，便于用户反馈排查。
     * 老人说不清「点一下就没了」是什么原因，crash_log.txt 是唯一线索：
     * 连电脑 `adb pull` 出来就能看到真实堆栈。
     */
    private fun installCrashHandler() {
        val def = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, t ->
            AppLog.crash(t)          // 写进 app.log，一次 pull 看全链路
            saveCrash(thread, t)     // 保留独立的 crash_log.txt（老习惯）
            def?.uncaughtException(thread, t)   // 仍按原样崩溃，用户能看到系统提示
        }
    }

    private fun saveCrash(thread: Thread, t: Throwable) {
        try {
            val dir = getExternalFilesDir(null) ?: filesDir
            val f = File(dir, "crash_log.txt")
            val ts = SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(Date())
            val sb = StringBuilder()
            sb.append("=== MEMOIR CRASH @ $ts ===\n")
            sb.append("Device: ${Build.MANUFACTURER} ${Build.MODEL} (SDK ${Build.VERSION.SDK_INT})\n")
            sb.append("Version: ${BuildConfig.VERSION_NAME}\n")
            sb.append("Thread: ${thread.name}\n")
            sb.append("Exception: ${t.javaClass.name}: ${t.message}\n")
            t.stackTrace.forEach { sb.append("    at $it\n") }
            var cause = t.cause
            while (cause != null) {
                sb.append("Caused by: ${cause.javaClass.name}: ${cause.message}\n")
                cause.stackTrace.forEach { sb.append("    at $it\n") }
                cause = cause.cause
            }
            sb.append("\n")
            f.writeText(sb.toString())   // 只留最新一次，adb pull 后直接看
        } catch (e: Exception) {
            Log.e(TAG, "崩溃日志写入失败", e)   // 兜底逻辑自己不能再崩
        }
    }
}
