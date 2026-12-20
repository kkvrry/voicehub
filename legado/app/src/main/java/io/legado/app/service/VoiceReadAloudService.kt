package io.legado.app.service

import android.app.PendingIntent
import android.net.Uri
import androidx.lifecycle.lifecycleScope
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import io.legado.app.constant.AppLog
import io.legado.app.constant.EventBus
import io.legado.app.constant.PreferKey
import io.legado.app.data.appDb
import io.legado.app.data.entities.Book
import io.legado.app.data.entities.BookChapter
import io.legado.app.exception.NoStackTraceException
import io.legado.app.help.config.AppConfig
import io.legado.app.help.coroutine.Coroutine
import io.legado.app.model.ReadBook
import io.legado.app.utils.getPrefBoolean
import io.legado.app.utils.observeEvent
import io.legado.app.utils.servicePendingIntent
import io.legado.app.utils.toastOnUiLegacy
import io.legado.app.voice.PreparedChapter
import io.legado.app.voice.VoiceConfig
import io.legado.app.voice.VoiceManager
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers.Main
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.File

/**
 * VoiceHub 在线朗读。
 *
 * 预取窗口：播放列表只挂当前段；后台只合成当前段之后提前缓存段数（默认 3，可设置）以内的段落，
 * 当前段播完再推进。暂停即取消进行中的合成，恢复时补齐窗口。
 * 整章或整书的语音准备由目录页的手动缓存与导出触发。
 */
class VoiceReadAloudService : BaseReadAloudService(), Player.Listener {

    private val exoPlayer: ExoPlayer by lazy {
        ExoPlayer.Builder(this)
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(C.USAGE_MEDIA)
                    .setContentType(C.AUDIO_CONTENT_TYPE_SPEECH)
                    .build(),
                false
            )
            .build()
    }
    private val speechSpeed: Float
        get() = ((AppConfig.speechRatePlay + 5) / 10f).coerceIn(0.5f, 2.5f)
    private var loadTask: Coroutine<*>? = null
    private var prefetchTask: Coroutine<*>? = null
    private var playIndexJob: Job? = null
    private var playErrorNo = 0
    private var currentAudio: File? = null
    private var preparedRef: PreparedChapter? = null
    private var preparedChapterIndex = -1
    private var preparedSourceHash = 0
    private var preparedSignature = ""
    private var nextPreparedRef: PreparedChapter? = null
    private var nextPreparedChapterIndex = -1
    private var nextPreparedSourceHash = 0
    private var nextPreparedSignature = ""
    private val prepareLock = Mutex()

    override fun onCreate() {
        super.onCreate()
        exoPlayer.addListener(this)
        VoiceManager.clearTemp()
        // 音色/引擎/分角色配置变更时不中断当前段播放：只让内存中的章节准备失效并按新配置续上预取窗口
        observeEvent<Boolean>(EventBus.VOICE_CONFIG_CHANGED) {
            preparedRef = null
            preparedSignature = ""
            nextPreparedRef = null
            nextPreparedSignature = ""
            prefetchTask?.cancel()
            prefetchTask = null
            if (!pause && currentAudio != null) {
                ensurePrefetch()
            }
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        loadTask?.cancel()
        prefetchTask?.cancel()
        playIndexJob?.cancel()
        exoPlayer.release()
    }

    override fun onBeforeDestroy() {
        if (!pause) syncPlaybackPosition(true)
    }

    private fun currentPlaybackPosition(): Int {
        val textLen = contentList.getOrNull(nowSpeak)?.length ?: 0
        if (textLen <= 0) return readAloudNumber.coerceAtLeast(0)
        val duration = exoPlayer.duration
        val position = exoPlayer.currentPosition
        val played = if (duration > 0 && position > 0) {
            (textLen.toLong() * position.coerceAtMost(duration).toLong() / duration)
                .toInt().coerceIn(0, textLen)
        } else {
            0
        }
        return (readAloudNumber + played).coerceAtLeast(0)
    }

    private fun syncPlaybackPosition(save: Boolean) {
        val chapter = textChapter ?: return
        if (ReadBook.curTextChapter !== chapter) return
        val pos = currentPlaybackPosition()
        ReadBook.durChapterPos = pos
        ReadBook.book?.durChapterPos = pos
        if (save) ReadBook.saveRead()
    }

    override fun play() {
        pageChanged = false
        loadTask?.cancel()
        prefetchTask?.cancel()
        currentAudio = null
        exoPlayer.stop()
        exoPlayer.clearMediaItems()
        runCatching { exoPlayer.setPlaybackSpeed(speechSpeed) }
        if (!requestFocus()) return
        if (contentList.isEmpty()) {
            val msg = "没有可朗读的正文"
            AppLog.put(msg)
            this@VoiceReadAloudService.toastOnUiLegacy(msg)
            pauseReadAloud()
            stopSelf()
        } else {
            super.play()
            startPlayback()
        }
    }

    override fun playStop() {
        loadTask?.cancel()
        prefetchTask?.cancel()
        exoPlayer.stop()
        playIndexJob?.cancel()
    }

    /** 推进到下一段；返回 false 表示已到章末并触发换章 */
    private fun advanceToNextParagraph(): Boolean {
        if (nowSpeak !in contentList.indices) return false
        readAloudNumber += contentList[nowSpeak].length + 1 - paragraphStartPos
        paragraphStartPos = 0
        return if (nowSpeak < contentList.lastIndex) {
            nowSpeak++
            true
        } else {
            nextChapter()
            false
        }
    }

    /** 同章只准备一次（分段 + 角色分析），窗口补齐与手动缓存共用磁盘段缓存 */
    private suspend fun preparedFor(
        book: Book,
        chapter: BookChapter,
        paragraphs: List<String>
    ): PreparedChapter = prepareLock.withLock {
        val hash = paragraphs.hashCode()
        val bookKey = VoiceManager.bookKey(book)
        val signature = VoiceConfig.soundSignature(bookKey)
        val cached = preparedRef
        if (cached != null && preparedChapterIndex == chapter.index &&
            preparedSourceHash == hash && cached.bookKey == bookKey &&
            preparedSignature == signature
        ) {
            return@withLock cached
        }
        val preloaded = nextPreparedRef
        if (preloaded != null && nextPreparedChapterIndex == chapter.index &&
            nextPreparedSourceHash == hash && preloaded.bookKey == bookKey &&
            nextPreparedSignature == signature
        ) {
            preparedRef = preloaded
            preparedChapterIndex = nextPreparedChapterIndex
            preparedSourceHash = nextPreparedSourceHash
            preparedSignature = nextPreparedSignature
            nextPreparedRef = null
            nextPreparedChapterIndex = -1
            nextPreparedSourceHash = 0
            nextPreparedSignature = ""
            return@withLock preloaded
        }
        val next = VoiceManager.prepare(book, chapter, paragraphs)
        preparedRef = next
        preparedChapterIndex = chapter.index
        preparedSourceHash = hash
        preparedSignature = signature
        if (next.analysisError != null) {
            val reason = next.analysisError
            AppLog.put("角色分析失败，使用默认音色：$reason")
            this@VoiceReadAloudService.toastOnUiLegacy("角色分析失败，使用默认音色：$reason")
        }
        next
    }

    /** 取当前段并挂入播放器；首段缺失时等合成完成，已缓存时直接播放 */
    private fun startPlayback() {
        if (pause) return
        loadTask?.cancel()
        val index = nowSpeak
        loadTask = execute {
            ensureActive()
            val book = ReadBook.book ?: throw NoStackTraceException("book is null")
            val chapter = textChapter?.chapter ?: throw NoStackTraceException("chapter is null")
            val paragraphs = contentList
            if (paragraphs.isEmpty()) throw NoStackTraceException("本章没有可朗读的正文")
            if (index !in paragraphs.indices) throw NoStackTraceException("朗读段落越界")
            val prepared = preparedFor(book, chapter, paragraphs)
            ensureActive()
            if (prepared.paragraphs[index].sentences.isEmpty()) {
                withContext(Main) {
                    if (pause || nowSpeak != index) return@withContext
                    if (advanceToNextParagraph()) startPlayback()
                }
                return@execute
            }
            val file = VoiceManager.paragraphAudio(prepared, index)
            ensureActive()
            withContext(Main) {
                if (pause || nowSpeak != index) return@withContext
                playAudio(file)
                ensurePrefetch()
            }
        }.onError {
            if (it is CancellationException) return@onError
            if (pause) return@onError
            val reason = it.localizedMessage?.takeIf { msg -> msg.isNotBlank() } ?: "未知错误"
            val message = "语音生成失败：$reason"
            AppLog.put("朗读出错\n$message", it)
            this@VoiceReadAloudService.toastOnUiLegacy(message)
            stopSelf()
        }
    }

    private fun playAudio(file: File) {
        currentAudio = file
        val item = MediaItem.fromUri(Uri.fromFile(file))
        exoPlayer.setMediaItem(item)
        exoPlayer.prepare()
        exoPlayer.playWhenReady = !pause
        if (!pause) upPlayPos()
    }

    /** 预取当前段之后 N 段到磁盘缓存；临近章末时自动跨章预热下一章首段，不挂入播放列表 */
    private fun ensurePrefetch() {
        if (pause) return
        val prefetch = VoiceConfig.prefetchParagraphs
        if (prefetch <= 0) return
        if (prefetchTask?.isActive == true) return
        val startFrom = nowSpeak + 1
        prefetchTask = execute {
            val book = ReadBook.book ?: return@execute
            val chapter = textChapter?.chapter ?: return@execute
            val paragraphs = contentList
            val prepared = preparedFor(book, chapter, paragraphs)
            var index = startFrom
            while (true) {
                ensureActive()
                if (pause) break
                val cur = nowSpeak
                val end = minOf(paragraphs.lastIndex, cur + VoiceConfig.prefetchParagraphs)
                if (index <= cur) index = cur + 1
                if (index > end || index !in paragraphs.indices) break
                if (prepared.paragraphs[index].sentences.isEmpty()) {
                    index++
                    continue
                }
                try {
                    VoiceManager.paragraphAudio(prepared, index)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    // 预取失败不打断当前播放，播到该段时由播放任务重试并提示
                    AppLog.put("预取第 ${index + 1} 段失败\n${e.localizedMessage}", e)
                    break
                }
                index++
            }
            val remaining = nowSpeak + VoiceConfig.prefetchParagraphs - paragraphs.lastIndex
            if (!pause && remaining > 0) {
                prefetchNextChapter(book, chapter, remaining)
            }
        }.onError {
            if (it is CancellationException) return@onError
            if (!pause) AppLog.put("预取失败\n${it.localizedMessage}", it)
        }
    }

    /** 跨章无缝预取：临近章末时在后台预热下一章准备与前 N 段音频，失败不影响当前播放 */
    private suspend fun prefetchNextChapter(book: Book, current: BookChapter, count: Int) {
        try {
            val (nextChapter, nextParagraphs) = resolveNextChapter(book, current) ?: return
            if (nextParagraphs.isEmpty()) return
            val prepared = preparedNextFor(book, nextChapter, nextParagraphs)
            val limit = minOf(count, nextParagraphs.size)
            for (i in 0 until limit) {
                if (pause) break
                if (prepared.paragraphs[i].sentences.isEmpty()) continue
                VoiceManager.paragraphAudio(prepared, i)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            AppLog.put("跨章预取失败\n${e.localizedMessage}", e)
        }
    }

    private fun resolveNextChapter(book: Book, current: BookChapter): Pair<BookChapter, List<String>>? {
        val inMemory = ReadBook.nextTextChapter
        if (inMemory != null && !inMemory.chapter.isVolume && inMemory.chapter.index > current.index) {
            val byPage = getPrefBoolean(PreferKey.readAloudByPage)
            val list = inMemory.getNeedReadAloud(0, byPage, 0)
                .split("\n")
                .filter { it.isNotEmpty() }
            if (list.isNotEmpty()) return inMemory.chapter to list
        }
        var idx = current.index + 1
        while (idx < book.totalChapterNum) {
            val candidate = appDb.bookChapterDao.getChapter(book.bookUrl, idx) ?: break
            if (!candidate.isVolume) {
                val list = VoiceManager.chapterParagraphsOrNull(book, candidate) ?: return null
                return candidate to list
            }
            idx++
        }
        return null
    }

    private suspend fun preparedNextFor(
        book: Book,
        chapter: BookChapter,
        paragraphs: List<String>
    ): PreparedChapter = prepareLock.withLock {
        val hash = paragraphs.hashCode()
        val bookKey = VoiceManager.bookKey(book)
        val signature = VoiceConfig.soundSignature(bookKey)
        val cached = nextPreparedRef
        if (cached != null && nextPreparedChapterIndex == chapter.index &&
            nextPreparedSourceHash == hash && cached.bookKey == bookKey &&
            nextPreparedSignature == signature
        ) {
            return@withLock cached
        }
        val next = VoiceManager.prepare(book, chapter, paragraphs)
        nextPreparedRef = next
        nextPreparedChapterIndex = chapter.index
        nextPreparedSourceHash = hash
        nextPreparedSignature = signature
        next
    }

    override fun pauseReadAloud(abandonFocus: Boolean) {
        if (!pause) syncPlaybackPosition(true)
        super.pauseReadAloud(abandonFocus)
        kotlin.runCatching {
            loadTask?.cancel()
            prefetchTask?.cancel()
            playIndexJob?.cancel()
            exoPlayer.pause()
        }
    }

    override fun resumeReadAloud() {
        super.resumeReadAloud()
        kotlin.runCatching {
            val state = exoPlayer.playbackState
            if (pageChanged || currentAudio == null || exoPlayer.mediaItemCount == 0 ||
                state == Player.STATE_IDLE || state == Player.STATE_ENDED
            ) {
                play()
            } else {
                exoPlayer.play()
                upPlayPos()
                ensurePrefetch()
            }
        }
    }

    private fun upPlayPos() {
        playIndexJob?.cancel()
        val chapter = textChapter ?: return
        if (nowSpeak !in contentList.indices) return
        playIndexJob = lifecycleScope.launch {
            var pos = currentPlaybackPosition()
            if (ReadBook.curTextChapter === chapter) {
                ReadBook.durChapterPos = pos
                pageIndex = chapter.getPageIndexByCharIndex(pos)
                upTtsProgress(pos + 1)
            }
            var lastSave = System.currentTimeMillis()
            while (isActive) {
                pos = currentPlaybackPosition()
                if (ReadBook.curTextChapter === chapter) {
                    ReadBook.durChapterPos = pos
                    val page = chapter.getPageIndexByCharIndex(pos)
                    if (page != pageIndex) {
                        pageIndex = page
                        upTtsProgress(pos + 1)
                    }
                }
                val now = System.currentTimeMillis()
                if (now - lastSave >= 5000) {
                    lastSave = now
                    ReadBook.book?.durChapterPos = pos
                    ReadBook.saveRead()
                }
                delay(200)
            }
        }
    }

    override fun upSpeechRate(reset: Boolean) {
        runCatching {
            exoPlayer.setPlaybackSpeed(speechSpeed)
            if (!pause) upPlayPos()
        }
    }

    override fun onPlaybackStateChanged(playbackState: Int) {
        super.onPlaybackStateChanged(playbackState)
        when (playbackState) {
            Player.STATE_READY -> {
                if (pause) return
                playErrorNo = 0
                runCatching { exoPlayer.setPlaybackSpeed(speechSpeed) }
                exoPlayer.play()
                upPlayPos()
            }

            Player.STATE_ENDED -> {
                playErrorNo = 0
                // 当前段播完：先停进度推进，避免下一段尚未挂载时用上一段时长换算错位
                playIndexJob?.cancel()
                if (advanceToNextParagraph()) {
                    currentAudio = null
                    runCatching { exoPlayer.stop() }
                    startPlayback()
                }
            }

            else -> Unit
        }
    }

    override fun onPlayerError(error: PlaybackException) {
        super.onPlayerError(error)
        AppLog.put("朗读错误\n${contentList.getOrNull(nowSpeak)}", error)
        playErrorNo++
        if (playErrorNo >= 5) {
            val message = "朗读连续5次错误（${error.localizedMessage}）"
            this@VoiceReadAloudService.toastOnUiLegacy(message)
            pauseReadAloud()
            stopSelf()
            return
        }
        if (playErrorNo == 1) {
            this@VoiceReadAloudService.toastOnUiLegacy("音频播放失败，正在重新生成该段")
        }
        // 清掉当前段缓存后重新合成；连续失败 5 次停止
        val failed = currentAudio
        currentAudio = null
        val book = ReadBook.book
        val chapter = textChapter?.chapter
        val failedPara = nowSpeak
        if (failed != null && book != null && chapter != null) {
            execute {
                runCatching { VoiceManager.clearParagraphCache(book, chapter.index, failedPara) }
            }.onFinally {
                if (!pause) startPlayback()
            }
        } else {
            startPlayback()
        }
    }

    override fun aloudServicePendingIntent(actionStr: String): PendingIntent? {
        return servicePendingIntent<VoiceReadAloudService>(actionStr)
    }
}
