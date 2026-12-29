package com.yishu.memoir.net

import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context
import com.yishu.memoir.Config
import com.yishu.memoir.record.UploadQueue
import com.yishu.memoir.util.AppLog
import com.yishu.memoir.util.AuthGuard
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancelChildren
import kotlinx.coroutines.launch

/**
 * 后台补传任务（2026-12-14 A6）。
 * 进程被杀/断网录完后，靠系统 JobScheduler 在网络恢复时自动拉起补传，
 * 用户不用再打开 APP。用系统 API，不引第三方库。
 */
class SyncJobService : JobService() {

    companion object {
        private const val JOB_ID = 4101

        fun schedule(ctx: Context) {
            runCatching {
                val jm = ctx.getSystemService(Context.JOB_SCHEDULER_SERVICE) as JobScheduler
                if (jm.getPendingJob(JOB_ID) != null) return
                val job = JobInfo.Builder(
                    JOB_ID, ComponentName(ctx, SyncJobService::class.java)
                )
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                    .setPersisted(true)
                    .setPeriodic(15 * 60 * 1000L)
                    .build()
                jm.schedule(job)
                AppLog.i("SyncJob", "已排后台补传任务")
            }.onFailure { AppLog.w("SyncJob", "排任务失败：${it.message}") }
        }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onStartJob(params: JobParameters?): Boolean {
        val p = params ?: return false
        if (!Config.isConfigured(this)) return false
        if (AuthGuard.isExpired(this)) {
            AppLog.i("SyncJob", "凭证已失效，等用户重新登录后再补传")
            return false
        }
        scope.launch {
            try {
                val ops = OpQueue.pendingCount(this@SyncJobService)
                if (ops > 0) {
                    AppLog.i("SyncJob", "后台补传 $ops 条待送操作")
                    OpQueue.flush(this@SyncJobService)
                }
                val drafts = UploadQueue.pending(this@SyncJobService).size
                if (drafts > 0) {
                    AppLog.i("SyncJob", "后台补传 $drafts 段录音")
                    UploadQueue.flush(this@SyncJobService)
                }
            } catch (e: Exception) {
                AppLog.e("SyncJob", "后台补传异常：${e.message}", e)
            } finally {
                jobFinished(p, false)
            }
        }
        return true
    }

    override fun onStopJob(params: JobParameters?): Boolean {
        scope.coroutineContext.cancelChildren()
        return true
    }
}
