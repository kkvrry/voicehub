package io.legado.app.service

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import io.legado.app.R
import io.legado.app.base.BaseService
import io.legado.app.constant.AppConst
import io.legado.app.constant.AppLog
import io.legado.app.constant.EventBus
import io.legado.app.constant.IntentAction
import io.legado.app.constant.NotificationId
import io.legado.app.data.appDb
import io.legado.app.data.entities.Book
import io.legado.app.data.entities.BookChapter
import io.legado.app.utils.postEvent
import io.legado.app.utils.servicePendingIntent
import io.legado.app.utils.toastOnUi
import io.legado.app.voice.VoiceManager
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers.IO
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import splitties.systemservices.notificationManager

/**
 * 语音批量任务前台服务：负责手动「缓存章节」与「导出语音」，
 * 在通知栏持续展示进度条并提供取消按钮，避免切后台或锁屏被系统回收。
 */
class VoiceTaskService : BaseService() {

    companion object {
        private const val EXTRA_MODE = "mode"
        private const val EXTRA_BOOK_URL = "bookUrl"
        private const val EXTRA_CHAPTER_INDEXES = "chapterIndexes"
        private const val MODE_CACHE = "cache"
        private const val MODE_EXPORT = "export"

        @Volatile
        var isRunning: Boolean = false
            private set

        @Volatile
        var statusText: String = ""
            private set

        fun startCache(context: Context, book: Book, chapters: List<BookChapter>) {
            start(context, MODE_CACHE, book, chapters)
        }

        fun startExport(context: Context, book: Book, chapters: List<BookChapter>) {
            start(context, MODE_EXPORT, book, chapters)
        }

        private fun start(context: Context, mode: String, book: Book, chapters: List<BookChapter>) {
            val intent = Intent(context, VoiceTaskService::class.java).apply {
                action = IntentAction.start
                putExtra(EXTRA_MODE, mode)
                putExtra(EXTRA_BOOK_URL, book.bookUrl)
                putExtra(EXTRA_CHAPTER_INDEXES, chapters.map { it.index }.toIntArray())
            }
            ContextCompat.startForegroundService(context, intent)
        }

        fun stop(context: Context) {
            if (!isRunning) return
            val intent = Intent(context, VoiceTaskService::class.java).apply {
                action = IntentAction.stop
            }
            ContextCompat.startForegroundService(context, intent)
        }
    }

    private var taskJob: Job? = null
    private var titleText = "语音任务"
    private var contentText = "准备中…"
    private var progressMax = 0
    private var progressCur = 0
    private var lastNotifyAt = 0L

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            IntentAction.start -> {
                if (taskJob?.isActive == true) {
                    toastOnUi("后台正在处理语音任务")
                    return super.onStartCommand(intent, flags, startId)
                }
                val mode = intent.getStringExtra(EXTRA_MODE) ?: MODE_CACHE
                val bookUrl = intent.getStringExtra(EXTRA_BOOK_URL).orEmpty()
                val indexes = intent.getIntArrayExtra(EXTRA_CHAPTER_INDEXES) ?: IntArray(0)
                if (bookUrl.isBlank() || indexes.isEmpty()) {
                    stopSelf()
                    return super.onStartCommand(intent, flags, startId)
                }
                runTask(mode, bookUrl, indexes.toSet())
            }

            IntentAction.stop -> {
                taskJob?.cancel()
                stopSelf()
            }
        }
        return super.onStartCommand(intent, flags, startId)
    }

    override fun onDestroy() {
        taskJob?.cancel()
        isRunning = false
        statusText = ""
        super.onDestroy()
    }

    private fun runTask(mode: String, bookUrl: String, indexSet: Set<Int>) {
        isRunning = true
        val isExport = mode == MODE_EXPORT
        titleText = if (isExport) "导出语音" else "缓存语音"
        contentText = "准备中…"
        statusText = "$titleText：$contentText"
        progressMax = indexSet.size
        progressCur = 0
        upTaskNotification(force = true)

        taskJob = lifecycleScope.launch {
            try {
                val (book, chapters) = withContext(IO) {
                    val b = appDb.bookDao.getBook(bookUrl)
                    val list = if (b != null) {
                        appDb.bookChapterDao.getChapterList(b.bookUrl)
                            .filter { !it.isVolume && it.index in indexSet }
                    } else {
                        emptyList()
                    }
                    b to list
                }
                if (book == null || chapters.isEmpty()) {
                    toastOnUi("没有可处理的章节")
                    return@launch
                }
                titleText = if (isExport) "导出语音 · ${book.name}" else "缓存语音 · ${book.name}"
                progressMax = chapters.size
                progressCur = 0
                upTaskNotification(force = true)

                val result = withContext(IO) {
                    if (isExport) {
                        var doneCount = 0
                        val folder = VoiceManager.exportChapters(
                            this@VoiceTaskService,
                            book,
                            chapters
                        ) { msg ->
                            if (msg.startsWith("打包 ")) doneCount++
                            progressCur = doneCount.coerceAtMost(progressMax)
                            contentText = msg
                            statusText = "$titleText：$msg"
                            upTaskNotification(force = false)
                        }
                        "已导出到 $folder"
                    } else {
                        val count = VoiceManager.cacheChapters(
                            book,
                            chapters,
                            onProgress = { msg ->
                                contentText = msg
                                statusText = "$titleText：$msg"
                                upTaskNotification(force = false)
                            },
                            onChapterDone = { done, total ->
                                progressCur = done
                                progressMax = total
                                postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
                                upTaskNotification(force = true)
                            }
                        )
                        if (count > 0) "已缓存 $count 章" else "没有可缓存的正文"
                    }
                }
                postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
                toastOnUi(result)
            } catch (_: CancellationException) {
                postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
                toastOnUi("${if (isExport) "导出" else "缓存"}已取消")
            } catch (e: Exception) {
                AppLog.put("$titleText 失败\n${e.localizedMessage}", e)
                toastOnUi("${if (isExport) "导出" else "缓存"}失败：${e.localizedMessage.orEmpty()}")
            } finally {
                isRunning = false
                statusText = ""
                stopSelf()
            }
        }
    }

    @SuppressLint("MissingPermission")
    override fun upNotification() {
        startForeground(NotificationId.VoiceTaskService, buildNotification())
    }

    @SuppressLint("MissingPermission")
    private fun upTaskNotification(force: Boolean) {
        val now = System.currentTimeMillis()
        if (!force && now - lastNotifyAt < 250) return
        lastNotifyAt = now
        notificationManager.notify(NotificationId.VoiceTaskService, buildNotification())
    }

    private fun buildNotification() =
        NotificationCompat.Builder(this, AppConst.channelIdDownload)
            .setSmallIcon(R.drawable.ic_volume_up)
            .setContentTitle(titleText)
            .setContentText(contentText)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setProgress(progressMax, progressCur, progressMax <= 0)
            .addAction(
                R.drawable.ic_stop_black_24dp,
                getString(R.string.cancel),
                servicePendingIntent<VoiceTaskService>(IntentAction.stop)
            )
            .build()
}
