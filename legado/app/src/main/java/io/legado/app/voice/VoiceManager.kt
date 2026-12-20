package io.legado.app.voice

import android.content.ContentValues
import android.content.Context
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import io.legado.app.data.entities.Book
import io.legado.app.data.entities.BookChapter
import io.legado.app.help.book.BookHelp
import io.legado.app.help.book.ContentProcessor
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import splitties.init.appCtx
import java.io.File
import java.io.IOException
import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap

data class PreparedSentence(
    val text: String,
    val speaker: String,
    val emotion: String,
    val voiceId: String
)

data class PreparedParagraph(
    val index: Int,
    val text: String,
    val sentences: List<PreparedSentence>
)

data class PreparedChapter(
    val bookKey: String,
    val chapterIndex: Int,
    val paragraphs: List<PreparedParagraph>,
    val analysisError: String? = null,
    val ns: String = ""
)

object VoiceManager {
    private const val NARRATOR = "旁白"
    private const val UNKNOWN = "未知"
    // 段落接收后直接编码为 24kHz 单声道 48kbps AAC-LC（体积小、贴合人声）；导出优先无损直拼
    private const val ROW_GAP_MS = 120
    private const val CHAPTER_LEAD_MS = 3_000
    private const val CHAPTER_TAIL_MS = 5_000
    private const val EXPORT_AAC_BITRATE = AudioExport.CACHE_BITRATE
    private const val CACHE_AAC_BITRATE = AudioExport.CACHE_BITRATE
    private const val MIN_SECONDS_PER_CHAR = 0.10
    // 压缩格式（无时长解析）的极低下界：约 12kbps 以下才会触发，只拦严重截断
    private const val MIN_BYTES_PER_CHAR = 120
    private const val ANALYSIS_RETRY_MS = 10 * 60_000L

    /** 段合成锁按段键分配，手动缓存与播放预取互不阻塞，同段不重复合成 */
    private class ParagraphLock {
        val mutex = Mutex()
        var waiters = 0
    }

    private val paragraphLocks = ConcurrentHashMap<String, ParagraphLock>()

    /** 角色分析失败记录（key = bookKey/chapter/hash/对白数）：10 分钟内不重复请求，避免每次播放都撞失败 */
    private val analysisFailures = ConcurrentHashMap<String, Pair<Long, String>>()

    private suspend fun <T> withParagraphLock(key: String, block: suspend () -> T): T {
        val ref = paragraphLocks.compute(key) { _, old ->
            (old ?: ParagraphLock()).also { it.waiters++ }
        }!!
        try {
            return ref.mutex.withLock { block() }
        } finally {
            paragraphLocks.computeIfPresent(key) { _, cur ->
                cur.waiters--
                if (cur.waiters <= 0) null else cur
            }
        }
    }

    private fun root(bookKey: String): File =
        if (VoiceConfig.bookCacheEnabled(bookKey)) {
            File(appCtx.filesDir, "voicehub")
        } else {
            File(appCtx.cacheDir, "voicehub_tmp")
        }

    private fun chaptersDir(bookKey: String): File = File(root(bookKey), "chapters")
    private fun analysisDir(bookKey: String): File = File(root(bookKey), "analysis")
    private fun audioRoot(bookKey: String): File = File(root(bookKey), "audio")

    fun clearTemp() {
        try {
            File(appCtx.cacheDir, "voicehub_tmp").deleteRecursively()
        } catch (_: Exception) {
        }
        try {
            File(appCtx.cacheDir, "voice_cache_tmp").deleteRecursively()
        } catch (_: Exception) {
        }
    }

    fun bookKey(book: Book): String = sha1(book.bookUrl).take(12)

    private fun sha1(text: String): String {
        val md = MessageDigest.getInstance("SHA-1")
        return md.digest(text.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
    }

    private fun audioDir(bookKey: String, chapterIndex: Int): File =
        File(audioRoot(bookKey), "$bookKey/$chapterIndex")

    private fun chapterFile(bookKey: String, chapterIndex: Int): File =
        File(chaptersDir(bookKey), "$bookKey/$chapterIndex.json")

    private fun analysisFile(bookKey: String, chapterIndex: Int): File =
        File(analysisDir(bookKey), "$bookKey/$chapterIndex.json")

    suspend fun prepare(
        book: Book,
        chapter: BookChapter,
        paragraphs: List<String>,
        onStage: (String) -> Unit = {}
    ): PreparedChapter = withContext(Dispatchers.IO) {
        val bookKey = bookKey(book)
        val paraFrags = paragraphs.map { VoiceText.splitParagraph(it) }
        val dialogueItems = ArrayList<Pair<Int, String>>()
        var dialogueIdx = 0
        val fragDialogueIds = paraFrags.map { frags ->
            frags.map { frag ->
                if (frag.dialogue) {
                    val id = dialogueIdx++
                    dialogueItems.add(id to frag.text)
                    id
                } else {
                    -1
                }
            }
        }
        var analysisError: String? = null
        val analysis: Map<Int, Speech> = if (dialogueItems.isEmpty()) {
            emptyMap()
        } else {
            val hash = sha1(paragraphs.joinToString("\u0001") { trimParagraph(it) })
            val cached = readAnalysis(bookKey, chapter.index, hash, dialogueItems.size)
            if (cached != null) {
                cached
            } else if (VoiceConfig.bookAnalysisEnabled(bookKey) && VoiceConfig.hasDeepSeek()) {
                val failKey = "$bookKey/${chapter.index}/$hash/${dialogueItems.size}"
                val failed = analysisFailures[failKey]
                if (failed != null && System.currentTimeMillis() - failed.first < ANALYSIS_RETRY_MS) {
                    analysisError = "角色分析失败：${failed.second}"
                    emptyMap()
                } else {
                    onStage("分析角色")
                    try {
                        val result = VoiceAnalyzer.analyze(
                            book.name,
                            chapter.title,
                            paragraphs.joinToString("\n"),
                            dialogueItems,
                            VoiceConfig.emotionsFor(VoiceConfig.ns())
                        )
                        if (result.isNotEmpty()) {
                            saveAnalysis(bookKey, chapter.index, hash, result)
                            analysisFailures.remove(failKey)
                        }
                        result
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        val reason = e.localizedMessage ?: "角色分析失败"
                        analysisError = reason
                        analysisFailures[failKey] = System.currentTimeMillis() to reason
                        emptyMap()
                    }
                }
            } else {
                emptyMap()
            }
        }
        val defaultVoice = VoiceConfig.defaultVoice()
        val ns = VoiceConfig.ns()
        val roles = VoiceConfig.roles(bookKey, ns)
        val speakers = analysis.values.map { it.speaker }
        if (speakers.isNotEmpty()) {
            VoiceConfig.addSpeakers(bookKey, speakers + listOf(NARRATOR))
        }
        val preparedParagraphs = ArrayList<PreparedParagraph>(paragraphs.size)
        for (p in paragraphs.indices) {
            val frags = paraFrags[p]
            val dlgIds = fragDialogueIds[p]
            val sentences = ArrayList<PreparedSentence>(frags.size)
            if (frags.isEmpty()) {
                val text = paragraphs[p].trim()
                if (text.isNotEmpty()) sentences.add(PreparedSentence(text, NARRATOR, "", defaultVoice))
            }
            for (f in frags.indices) {
                val frag = frags[f]
                val speech: Speech? = if (frag.dialogue && dlgIds[f] >= 0) analysis[dlgIds[f]] else null
                val speaker = if (frag.dialogue) (speech?.speaker?.ifBlank { UNKNOWN } ?: UNKNOWN) else NARRATOR
                val emotion = if (frag.dialogue) speech?.emotion.orEmpty() else ""
                val voiceId = if (speaker == UNKNOWN) defaultVoice else roles[speaker]?.ifBlank { defaultVoice } ?: defaultVoice
                sentences.add(PreparedSentence(frag.text, speaker, emotion, voiceId))
            }
            preparedParagraphs.add(PreparedParagraph(p, paragraphs[p], sentences))
        }
        PreparedChapter(bookKey, chapter.index, preparedParagraphs, analysisError, ns)
    }

    private fun readAnalysis(
        bookKey: String,
        chapterIndex: Int,
        hash: String,
        dialogueCount: Int
    ): Map<Int, Speech>? {
        val file = analysisFile(bookKey, chapterIndex)
        if (!file.isFile) return null
        return try {
            val obj = JSONObject(file.readText())
            if (obj.optString("hash") != hash) return null
            val rows = obj.optJSONObject("rows") ?: return null
            val map = LinkedHashMap<Int, Speech>()
            val keys = rows.keys()
            while (keys.hasNext()) {
                val k = keys.next().toIntOrNull() ?: continue
                val arr = rows.optJSONArray(k.toString()) ?: continue
                if (arr.length() >= 2) {
                    map[k] = Speech(arr.optString(0), arr.optString(1))
                }
            }
            if (map.isEmpty() && dialogueCount > 0) null else map
        } catch (_: Exception) {
            null
        }
    }

    private fun saveAnalysis(
        bookKey: String,
        chapterIndex: Int,
        hash: String,
        result: Map<Int, Speech>
    ) {
        synchronized(this) {
            try {
                val rows = JSONObject()
                result.forEach { (k, v) ->
                    rows.put(k.toString(), JSONArray().put(v.speaker).put(v.emotion))
                }
                val obj = JSONObject().put("hash", hash).put("rows", rows)
                val file = analysisFile(bookKey, chapterIndex)
                file.parentFile?.mkdirs()
                writeAtomic(file, obj.toString().toByteArray(Charsets.UTF_8))
            } catch (_: Exception) {
            }
        }
    }

    /** 去掉首尾空白与全角缩进，使缓存键不受阅读样式的段首缩进影响 */
    private fun trimParagraph(text: String): String =
        text.trim { it.code <= 0x20 || it == '　' }

    /** 段落缓存键只由段落原文（去首尾空白/缩进）决定：已缓存段永远直接复用，换音色/引擎/分角色/样式缩进均不失效 */
    private fun paragraphKey(paragraph: PreparedParagraph): String =
        sha1(trimParagraph(paragraph.text)).take(10)

    suspend fun paragraphAudio(
        prepared: PreparedChapter,
        paraIndex: Int
    ): File {
        val paragraph = prepared.paragraphs[paraIndex]
        if (paragraph.sentences.isEmpty()) throw IOException("段落没有可朗读文本")
        val pkey = paragraphKey(paragraph)
        val lockKey = "${prepared.bookKey}/${prepared.chapterIndex}/$pkey"
        return withParagraphLock(lockKey) {
            withContext(Dispatchers.IO) {
                val dir = audioDir(prepared.bookKey, prepared.chapterIndex)
                val ns = prepared.ns.ifBlank { VoiceConfig.ns() }
                val paraPrefix = "p${paraIndex}-$pkey"
                var cached = findAudioByKey(dir, prepared, paraIndex, pkey)
                if (cached != null && !cached.name.startsWith("$paraPrefix.")) {
                    // 标题显隐等导致段号偏移时命中过别的段号前缀，改名归位，便于按段清理
                    val ext = cached.name.substringAfterLast('.', "m4a")
                    val renamed = File(dir, "$paraPrefix.$ext")
                    if (!renamed.exists() && cached.renameTo(renamed)) cached = renamed
                }
                cached?.let {
                    markDone(prepared.bookKey, prepared.chapterIndex, paraIndex, prepared.paragraphs.size)
                    return@withContext it
                }
                if (paragraph.sentences.any { it.voiceId.isBlank() }) {
                    throw IOException("请先在朗读设置中选择默认音色")
                }
                // 逐句产物只作本次合成的临时文件，缓存只留段落成品（统一转 AAC）
                // 临时目录按段隔离，手动缓存与播放预取并行时互不删除
                val tmpDir = File(
                    File(appCtx.cacheDir, "voice_cache_tmp"),
                    "${prepared.bookKey}_${prepared.chapterIndex}_$pkey"
                )
                tmpDir.mkdirs()
                var encoded = false
                try {
                    val parts = ArrayList<File>(paragraph.sentences.size)
                    for ((si, sentence) in paragraph.sentences.withIndex()) {
                        ensureActive()
                        parts.addAll(synthesizeSentence(ns, sentence, tmpDir, si))
                    }
                    dir.mkdirs()
                    // 句/段之间统一补 120ms 静音（与电脑端行间静音一致），段尾同样留白衔接下一段
                    val out = File(dir, "$paraPrefix.m4a")
                    val temp = File(dir, "$paraPrefix.m4a.part")
                    temp.delete()
                    try {
                        // 先写临时文件再改名，编码中断不会留下能被当成缓存的残片
                        AudioExport.encodeM4a(
                            parts,
                            temp,
                            CACHE_AAC_BITRATE,
                            gapMs = ROW_GAP_MS,
                            tailMs = ROW_GAP_MS
                        )
                        if (out.exists()) out.delete()
                        if (!temp.renameTo(out)) {
                            temp.copyTo(out, overwrite = true)
                            temp.delete()
                        }
                    } finally {
                        if (temp.exists()) temp.delete()
                    }
                    // 同一段的旧键成品（换过音色/键规则或原文已变）不再有用，顺手清掉
                    dir.listFiles()?.forEach { old ->
                        if (old.isFile && old.name.startsWith("p$paraIndex-") && old.name != out.name) {
                            old.delete()
                        }
                    }
                    markDone(prepared.bookKey, prepared.chapterIndex, paraIndex, prepared.paragraphs.size)
                    encoded = true
                    out
                } finally {
                    // 整段落盘后才清临时目录；失败或取消时保留已完成的句子，下次同段合成直接复用
                    if (encoded) tmpDir.deleteRecursively()
                }
            }
        }
    }

    /**
     * 合成一句。句级断点：每句完成后写 `s{i}.ok` 与分片文件，失败/取消重跑同段时已完成的句子直接复用。
     * WAV 返回时长明显短于文本（或压缩格式体积低到异常）疑似截断时，拆小重发一次，避免整段缓存坏音频。
     */
    private suspend fun synthesizeSentence(
        ns: String,
        sentence: PreparedSentence,
        tmpDir: File,
        sentenceIndex: Int
    ): List<File> {
        currentCoroutineContext().ensureActive()
        val existing = sentenceParts(tmpDir, sentenceIndex)
        if (existing.isNotEmpty()) return existing
        tmpDir.listFiles()?.forEach { old ->
            if (old.isFile && old.name.startsWith("s${sentenceIndex}_")) old.delete()
        }
        File(tmpDir, "s$sentenceIndex.ok").delete()
        val bytes = VoiceEngines.synthesize(ns, sentence.voiceId, sentence.text, sentence.emotion)
        if (bytes.isEmpty()) throw IOException("引擎未返回音频")
        if (isLikelyTruncated(bytes, sentence.text)) {
            val pieces = VoiceText.splitForRetry(sentence.text)
            if (pieces.size > 1) {
                val out = ArrayList<File>(pieces.size)
                for ((pi, piece) in pieces.withIndex()) {
                    currentCoroutineContext().ensureActive()
                    val sub = VoiceEngines.synthesize(ns, sentence.voiceId, piece, sentence.emotion)
                    if (sub.isEmpty()) throw IOException("引擎未返回音频")
                    val part = File(tmpDir, "s${sentenceIndex}_$pi.${AudioJoin.kindOf(sub)}")
                    writeAtomic(part, sub)
                    out.add(part)
                }
                File(tmpDir, "s$sentenceIndex.ok").writeText(out.size.toString())
                return out
            }
        }
        val part = File(tmpDir, "s${sentenceIndex}_0.${AudioJoin.kindOf(bytes)}")
        writeAtomic(part, bytes)
        File(tmpDir, "s$sentenceIndex.ok").writeText("1")
        return listOf(part)
    }

    private fun sentenceParts(tmpDir: File, sentenceIndex: Int): List<File> {
        if (!File(tmpDir, "s$sentenceIndex.ok").isFile) return emptyList()
        return tmpDir.listFiles()
            ?.filter {
                it.isFile && it.length() > 0 && it.name.startsWith("s${sentenceIndex}_")
            }
            ?.sortedBy {
                it.name.removePrefix("s${sentenceIndex}_").substringBefore('.').toIntOrNull() ?: 0
            }
            ?: emptyList()
    }

    private fun isLikelyTruncated(bytes: ByteArray, text: String): Boolean {
        val chars = text.count { it.isLetterOrDigit() || it == '_' }
        if (chars < 12) return false
        val duration = wavDurationSeconds(bytes)
        if (duration != null) {
            // 保守下限：每秒 10 个有效字才怀疑截断；正常中文朗读约 0.17s/字
            return duration < chars * MIN_SECONDS_PER_CHAR
        }
        // 压缩格式没有可靠时长：只用极低字节下界兜底，只拦严重截断
        return bytes.size < chars * MIN_BYTES_PER_CHAR
    }

    private fun wavDurationSeconds(bytes: ByteArray): Double? {
        if (bytes.size < 44) return null
        if (String(bytes, 0, 4, Charsets.US_ASCII) != "RIFF" ||
            String(bytes, 8, 4, Charsets.US_ASCII) != "WAVE"
        ) {
            return null
        }
        val buf = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
        var pos = 12
        var sampleRate = 0
        var channels = 0
        var bits = 0
        var dataSize = -1L
        while (pos + 8 <= bytes.size) {
            val id = String(bytes, pos, 4, Charsets.US_ASCII)
            val size = buf.getInt(pos + 4).toLong() and 0xFFFFFFFFL
            val body = pos + 8
            if (id == "fmt " && body + 16 <= bytes.size) {
                channels = buf.getShort(body + 2).toInt() and 0xFFFF
                sampleRate = buf.getInt(body + 4)
                bits = buf.getShort(body + 14).toInt() and 0xFFFF
            } else if (id == "data") {
                val avail = (bytes.size - body).toLong().coerceAtLeast(0)
                dataSize = if (size > 0 && size <= avail) size else avail
            }
            val next = body.toLong() + size + (size and 1L)
            if (next <= pos || next > bytes.size.toLong()) break
            pos = next.toInt()
        }
        if (sampleRate <= 0 || channels <= 0 || bits <= 0 || dataSize <= 0) return null
        return dataSize.toDouble() / (sampleRate.toDouble() * channels * (bits / 8))
    }

    private fun findAudio(dir: File, prefix: String): File? {
        for (ext in listOf("mp3", "m4a", "wav")) {
            val f = File(dir, "$prefix.$ext")
            if (f.isFile && f.length() > 0) return f
        }
        return null
    }

    /** 先按「段号-键」精确命中；标题显隐变化导致段号偏移时，仅回捞原段号已失效的孤儿文件，避免偷挪同章相同原文段落的缓存 */
    private fun findAudioByKey(dir: File, prepared: PreparedChapter, paraIndex: Int, key: String): File? {
        findAudio(dir, "p$paraIndex-$key")?.let { return it }
        val suffix = "-$key"
        return dir.listFiles()?.firstOrNull { f ->
            if (!f.isFile || f.length() <= 0) return@firstOrNull false
            val name = f.name
            val extOk = name.endsWith("$suffix.mp3") ||
                name.endsWith("$suffix.m4a") ||
                name.endsWith("$suffix.wav")
            if (!extOk) return@firstOrNull false
            val oldIndex = name.removePrefix("p").substringBefore('-').toIntOrNull()
            if (oldIndex != null && oldIndex in prepared.paragraphs.indices &&
                paragraphKey(prepared.paragraphs[oldIndex]) == key
            ) {
                return@firstOrNull false
            }
            true
        }
    }

    private fun writeAtomic(file: File, bytes: ByteArray) {
        file.parentFile?.mkdirs()
        val tmp = File(file.parentFile, file.name + ".part")
        tmp.writeBytes(bytes)
        if (file.exists()) file.delete()
        if (!tmp.renameTo(file)) {
            tmp.copyTo(file, overwrite = true)
            tmp.delete()
        }
    }

    private fun markDone(bookKey: String, chapterIndex: Int, paraIndex: Int, total: Int) {
        if (!VoiceConfig.bookCacheEnabled(bookKey)) return
        synchronized(this) {
            try {
                val file = chapterFile(bookKey, chapterIndex)
                val old = if (file.isFile) JSONObject(file.readText()) else JSONObject()
                val done = old.optJSONArray("done") ?: JSONArray()
                if (old.optInt("total", 0) >= total &&
                    (0 until done.length()).any { done.optInt(it) == paraIndex }
                ) {
                    return@synchronized
                }
                val set = LinkedHashSet<Int>()
                for (i in 0 until done.length()) set.add(done.optInt(i))
                set.add(paraIndex)
                val arr = JSONArray()
                set.sorted().forEach { arr.put(it) }
                val next = JSONObject().put("total", maxOf(total, old.optInt("total", 0)))
                next.put("done", arr)
                file.parentFile?.mkdirs()
                writeAtomic(file, next.toString().toByteArray(Charsets.UTF_8))
            } catch (_: Exception) {
            }
        }
    }

    fun chapterStatus(book: Book, chapter: BookChapter): String? {
        val bookKey = bookKey(book)
        if (!VoiceConfig.bookCacheEnabled(bookKey)) return null
        val file = chapterFile(bookKey, chapter.index)
        if (!file.isFile) return null
        return statusOf(file)
    }

    /** 批量读取本书各章缓存状态（在 IO 线程调用），供目录列表一次取回，避免逐行读文件 */
    fun chapterStatuses(book: Book): Map<Int, String> {
        val bookKey = bookKey(book)
        if (!VoiceConfig.bookCacheEnabled(bookKey)) return emptyMap()
        val dir = File(chaptersDir(bookKey), bookKey)
        val files = dir.listFiles() ?: return emptyMap()
        val out = HashMap<Int, String>()
        for (file in files) {
            if (!file.isFile || !file.name.endsWith(".json")) continue
            val index = file.name.removeSuffix(".json").toIntOrNull() ?: continue
            val status = statusOf(file) ?: continue
            out[index] = status
        }
        return out
    }

    private fun statusOf(file: File): String? = try {
        val obj = JSONObject(file.readText())
        val total = obj.optInt("total", 0)
        val done = obj.optJSONArray("done")?.length() ?: 0
        when {
            total <= 0 || done <= 0 -> null
            done >= total -> "已缓存"
            else -> "缓存 $done/$total"
        }
    } catch (_: Exception) {
        null
    }

    // ---- 语音缓存管理（手动清除） ----

    private fun persistentRoot(): File = File(appCtx.filesDir, "voicehub")
    private fun tempRoot(): File = File(appCtx.cacheDir, "voicehub_tmp")

    private fun audioDirIn(base: File, bookKey: String, chapterIndex: Int): File =
        File(File(File(base, "audio"), bookKey), chapterIndex.toString())

    private fun chapterFileIn(base: File, bookKey: String, chapterIndex: Int): File =
        File(File(File(base, "chapters"), bookKey), "$chapterIndex.json")

    private fun dirSize(dir: File): Long =
        if (!dir.exists()) 0L else dir.walkBottomUp().filter { it.isFile }.sumOf { it.length() }

    fun formatCacheSize(bytes: Long): String = when {
        bytes >= 1L shl 30 -> String.format(Locale.CHINA, "%.1f GB", bytes / (1L shl 30).toDouble())
        bytes >= 1L shl 20 -> String.format(Locale.CHINA, "%.1f MB", bytes / (1L shl 20).toDouble())
        bytes >= 1L shl 10 -> String.format(Locale.CHINA, "%.1f KB", bytes / (1L shl 10).toDouble())
        else -> "$bytes B"
    }

    fun totalCacheSize(): Long = dirSize(persistentRoot())

    data class BookCache(val bookKey: String, val chapterCount: Int, val size: Long)

    fun listBookCaches(): List<BookCache> {
        val base = persistentRoot()
        val keys = LinkedHashSet<String>()
        File(base, "audio").listFiles()?.forEach { if (it.isDirectory) keys.add(it.name) }
        File(base, "chapters").listFiles()?.forEach { if (it.isDirectory) keys.add(it.name) }
        val list = ArrayList<BookCache>()
        for (key in keys) {
            val chapters = listChapterCaches(key)
            val size = chapters.sumOf { it.second }
            if (size > 0) list.add(BookCache(key, chapters.size, size))
        }
        return list.sortedByDescending { it.size }
    }

    fun listChapterCaches(bookKey: String): List<Pair<Int, Long>> {
        val base = persistentRoot()
        val indexes = LinkedHashSet<Int>()
        File(File(base, "audio"), bookKey).listFiles()?.forEach { dir ->
            if (dir.isDirectory) dir.name.toIntOrNull()?.let { indexes.add(it) }
        }
        File(File(base, "chapters"), bookKey).listFiles()?.forEach { f ->
            if (f.isFile && f.name.endsWith(".json")) {
                f.name.removeSuffix(".json").toIntOrNull()?.let { indexes.add(it) }
            }
        }
        return indexes.sorted().map { index ->
            index to chapterCacheSize(bookKey, index)
        }.filter { it.second > 0 }
    }

    fun chapterCacheSize(bookKey: String, chapterIndex: Int): Long {
        val base = persistentRoot()
        val audio = dirSize(audioDirIn(base, bookKey, chapterIndex))
        val state = chapterFileIn(base, bookKey, chapterIndex).let { if (it.isFile) it.length() else 0L }
        return audio + state
    }

    /** 只清某一段的成品音频并从章节完成列表移除，下次播放该段时重新合成 */
    fun clearParagraphCache(book: Book, chapterIndex: Int, paraIndex: Int) {
        val bookKey = bookKey(book)
        for (base in listOf(persistentRoot(), tempRoot())) {
            try {
                audioDirIn(base, bookKey, chapterIndex).listFiles()?.forEach { file ->
                    if (file.isFile && file.name.startsWith("p$paraIndex-")) file.delete()
                }
            } catch (_: Exception) {
            }
            synchronized(this) {
                try {
                    val stateFile = chapterFileIn(base, bookKey, chapterIndex)
                    if (stateFile.isFile) {
                        val obj = JSONObject(stateFile.readText())
                        val done = obj.optJSONArray("done")
                        if (done != null) {
                            val arr = JSONArray()
                            for (i in 0 until done.length()) {
                                val value = done.optInt(i)
                                if (value != paraIndex) arr.put(value)
                            }
                            obj.put("done", arr)
                            writeAtomic(stateFile, obj.toString().toByteArray(Charsets.UTF_8))
                        }
                    }
                } catch (_: Exception) {
                }
            }
        }
    }

    fun clearChapterCache(bookKey: String, chapterIndex: Int) {
        for (base in listOf(persistentRoot(), tempRoot())) {
            try {
                audioDirIn(base, bookKey, chapterIndex).deleteRecursively()
            } catch (_: Exception) {
            }
            try {
                chapterFileIn(base, bookKey, chapterIndex).delete()
            } catch (_: Exception) {
            }
            try {
                File(File(File(base, "analysis"), bookKey), "$chapterIndex.json").delete()
            } catch (_: Exception) {
            }
        }
        clearSentenceTmp("${bookKey}_${chapterIndex}_")
    }

    fun clearBookCache(bookKey: String) {
        for (base in listOf(persistentRoot(), tempRoot())) {
            try {
                File(File(base, "audio"), bookKey).deleteRecursively()
            } catch (_: Exception) {
            }
            try {
                File(File(base, "chapters"), bookKey).deleteRecursively()
            } catch (_: Exception) {
            }
            try {
                File(File(base, "analysis"), bookKey).deleteRecursively()
            } catch (_: Exception) {
            }
        }
        clearSentenceTmp("${bookKey}_")
    }

    fun clearAllCache() {
        for (base in listOf(persistentRoot(), tempRoot())) {
            try {
                File(base, "audio").deleteRecursively()
            } catch (_: Exception) {
            }
            try {
                File(base, "chapters").deleteRecursively()
            } catch (_: Exception) {
            }
            try {
                File(base, "analysis").deleteRecursively()
            } catch (_: Exception) {
            }
        }
        clearSentenceTmp("")
    }

    private fun clearSentenceTmp(prefix: String) {
        try {
            val root = File(appCtx.cacheDir, "voice_cache_tmp")
            if (!root.exists()) return
            if (prefix.isEmpty()) {
                root.deleteRecursively()
            } else {
                root.listFiles()?.forEach { child ->
                    if (child.name.startsWith(prefix)) child.deleteRecursively()
                }
            }
        } catch (_: Exception) {
        }
    }

    /**
     * 删除章节或目录倒序后重排章节序号，同步迁移语音产物（段落音频、章节状态、角色分析）。
     * mapping 为旧序号到新序号的对应；未出现在 mapping 中的旧章节产物直接清除。
     */
    fun remapChapterCaches(bookKey: String, mapping: Map<Int, Int>) {
        for (base in listOf(persistentRoot(), tempRoot())) {
            try {
                remapChildren(File(File(base, "audio"), bookKey), mapping, isDir = true)
                remapChildren(File(File(base, "chapters"), bookKey), mapping, isDir = false)
                remapChildren(File(File(base, "analysis"), bookKey), mapping, isDir = false)
            } catch (_: Exception) {
            }
        }
    }

    private fun remapChildren(parent: File, mapping: Map<Int, Int>, isDir: Boolean) {
        val files = parent.listFiles() ?: return
        val pending = ArrayList<Pair<File, File>>()
        for (file in files) {
            val stem = if (isDir) file.name else file.name.removeSuffix(".json")
            if (!isDir && !file.name.endsWith(".json")) continue
            val old = stem.toIntOrNull() ?: continue
            val next = mapping[old]
            if (next == null) {
                file.deleteRecursively()
                continue
            }
            if (next == old) continue
            val tmp = File(parent, ".remap-$old")
            if (moveFile(file, tmp)) {
                val name = if (isDir) next.toString() else "$next.json"
                pending.add(tmp to File(parent, name))
            }
        }
        for ((tmp, dest) in pending) {
            if (dest.exists()) dest.deleteRecursively()
            moveFile(tmp, dest)
        }
    }

    private fun moveFile(src: File, dest: File): Boolean {
        if (!src.exists()) return false
        return try {
            dest.parentFile?.mkdirs()
            if (src.renameTo(dest)) return true
            if (src.isDirectory) src.copyRecursively(dest, overwrite = true) else src.copyTo(dest, overwrite = true)
            src.deleteRecursively()
            true
        } catch (_: Exception) {
            false
        }
    }

    /** 目录重排（重跑规则、倒序）后清掉章节完成状态与角色分析；音频按原文键保留 */
    fun clearBookStates(bookKey: String) {
        for (base in listOf(persistentRoot(), tempRoot())) {
            try {
                File(File(base, "chapters"), bookKey).deleteRecursively()
            } catch (_: Exception) {
            }
            try {
                File(File(base, "analysis"), bookKey).deleteRecursively()
            } catch (_: Exception) {
            }
        }
    }

    fun resetStatus(bookKey: String? = null) {
        try {
            for (base in listOf(
                File(File(appCtx.filesDir, "voicehub"), "chapters"),
                File(File(appCtx.cacheDir, "voicehub_tmp"), "chapters")
            )) {
                if (bookKey == null) {
                    base.deleteRecursively()
                } else {
                    File(base, bookKey).deleteRecursively()
                }
            }
        } catch (_: Exception) {
        }
    }

    /** 缓存所选章节；已缓存段直接命中，取消后再次执行从剩余段继续。返回实际缓存章数 */
    suspend fun cacheChapters(
        book: Book,
        chapters: List<BookChapter>,
        onProgress: (String) -> Unit = {},
        onChapterDone: (done: Int, total: Int) -> Unit = { _, _ -> }
    ): Int {
        val list = chapters.filter { !it.isVolume }
        var done = 0
        for (chapter in list) {
            currentCoroutineContext().ensureActive()
            val paragraphs = chapterParagraphs(book, chapter)
            if (paragraphs.isEmpty()) continue
            onProgress("准备 ${chapter.title}")
            val prepared = prepare(book, chapter, paragraphs, onProgress)
            for (i in paragraphs.indices) {
                currentCoroutineContext().ensureActive()
                if (prepared.paragraphs[i].sentences.isEmpty()) continue
                onProgress("缓存 ${chapter.title} ${i + 1}/${paragraphs.size}")
                paragraphAudio(prepared, i)
            }
            done++
            onChapterDone(done, list.size)
        }
        return done
    }

    internal fun chapterParagraphsOrNull(book: Book, chapter: BookChapter): List<String>? {
        val content = BookHelp.getContent(book, chapter) ?: return null
        return ContentProcessor.get(book.name, book.origin)
            .getContent(book, chapter, content, includeTitle = true)
            .textList
    }

    private fun chapterParagraphs(book: Book, chapter: BookChapter): List<String> =
        chapterParagraphsOrNull(book, chapter)
            ?: throw IOException("《${chapter.title}》正文未就绪")

    suspend fun exportChapters(
        ctx: Context,
        book: Book,
        chapters: List<BookChapter>,
        onProgress: (String) -> Unit = {}
    ): String = withContext(Dispatchers.IO) {
        val cacheBookKey = bookKey(book)
        if (!VoiceConfig.bookCacheEnabled(cacheBookKey)) throw IOException("语音缓存已关闭")
        val exportList = chapters.filter { !it.isVolume }.sortedBy { it.index }
        if (exportList.isEmpty()) throw IOException("没有可导出的章节")
        val folder = sanitizeName(book.name).take(60).ifBlank { "未命名" }
        val tmpDir = File(ctx.cacheDir, "voice_export_tmp")
        tmpDir.deleteRecursively()
        tmpDir.mkdirs()
        // 序号从 1 连续编号（跳过卷名与无正文章节），位数按章节总数自动取两位数或三位数
        val pad = maxOf(
            exportList.size,
            book.totalChapterNum
        ).toString().length.coerceAtLeast(2)
        var exported = 0
        try {
            for (chapter in exportList) {
                currentCoroutineContext().ensureActive()
                onProgress("准备 ${chapter.title}")
                val paragraphs = chapterParagraphs(book, chapter)
                if (paragraphs.isEmpty()) continue
                val prepared = prepare(book, chapter, paragraphs, onProgress)
                val parts = ArrayList<File>(paragraphs.size)
                for (i in paragraphs.indices) {
                    currentCoroutineContext().ensureActive()
                    if (prepared.paragraphs[i].sentences.isEmpty()) continue
                    onProgress("生成 ${chapter.title} ${i + 1}/${paragraphs.size}")
                    parts.add(paragraphAudio(prepared, i))
                }
                if (parts.isEmpty()) continue
                onProgress("打包 ${chapter.title}")
                val merged = File(tmpDir, "chapter_${chapter.index}.m4a")
                AudioExport.mergeOrEncodeM4a(
                    parts,
                    merged,
                    EXPORT_AAC_BITRATE,
                    leadMs = CHAPTER_LEAD_MS,
                    tailMs = CHAPTER_TAIL_MS
                )
                val ordinal = (exported + 1).toString().padStart(pad, '0')
                val chapterName = sanitizeName(chapter.title).take(60).ifBlank { "第${exported + 1}章" }
                val fileName = "$ordinal-$chapterName.m4a"
                writeExportFile(ctx, folder, fileName, "audio/mp4", merged)
                merged.delete()
                exported++
            }
            if (exported == 0) throw IOException("没有可导出的音频")
        } finally {
            tmpDir.deleteRecursively()
        }
        "Music/$folder"
    }

    private fun sanitizeName(raw: String): String =
        raw.replace(Regex("[\\\\/:*?\"<>|\\r\\n]"), "_").trim()

    private fun writeExportFile(
        ctx: Context,
        folder: String,
        name: String,
        mime: String,
        src: File
    ) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val resolver = ctx.contentResolver
            val relPath = Environment.DIRECTORY_MUSIC + "/" + folder + "/"
            try {
                resolver.delete(
                    MediaStore.Audio.Media.EXTERNAL_CONTENT_URI,
                    "${MediaStore.MediaColumns.DISPLAY_NAME}=? AND ${MediaStore.MediaColumns.RELATIVE_PATH}=?",
                    arrayOf(name, relPath)
                )
            } catch (_: Exception) {
            }
            val values = ContentValues().apply {
                put(MediaStore.MediaColumns.DISPLAY_NAME, name)
                put(MediaStore.MediaColumns.MIME_TYPE, mime)
                put(MediaStore.MediaColumns.RELATIVE_PATH, relPath)
                put(MediaStore.MediaColumns.IS_PENDING, 1)
            }
            val uri = resolver.insert(MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, values)
                ?: throw IOException("无法创建导出文件")
            try {
                resolver.openOutputStream(uri)?.use { out ->
                    src.inputStream().use { it.copyTo(out) }
                } ?: throw IOException("无法写入导出文件")
                resolver.update(
                    uri,
                    ContentValues().apply { put(MediaStore.MediaColumns.IS_PENDING, 0) },
                    null,
                    null
                )
            } catch (e: Exception) {
                try {
                    resolver.delete(uri, null, null)
                } catch (_: Exception) {
                }
                throw e
            }
        } else {
            val dir = File(
                Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_MUSIC),
                folder
            )
            if (!dir.exists()) dir.mkdirs()
            src.copyTo(File(dir, name), overwrite = true)
        }
    }
}

object AudioJoin {
    fun kindOf(file: File): String {
        val head = ByteArray(12)
        file.inputStream().use { input ->
            val n = input.read(head)
            if (n <= 0) return "mp3"
            return kindOf(head.copyOf(n))
        }
    }

    fun kindOf(head: ByteArray): String {
        if (head.isEmpty()) return "mp3"
        if (head.size >= 4 && String(head, 0, 4, Charsets.US_ASCII) == "RIFF") return "wav"
        if (head.size >= 8 && String(head, 4, 4, Charsets.US_ASCII) == "ftyp") return "m4a"
        if (head[0] == 0xFF.toByte()) return "mp3"
        if (head.size >= 3 && head[0] == 'I'.code.toByte() && head[1] == 'D'.code.toByte() && head[2] == '3'.code.toByte()) return "mp3"
        return "mp3"
    }

    fun concat(files: List<File>, dest: File, kind: String) {
        dest.parentFile?.mkdirs()
        val tmp = File(dest.parentFile, dest.name + ".part")
        tmp.outputStream().use { joinFiles(it, kind, files) }
        if (dest.exists()) dest.delete()
        if (!tmp.renameTo(dest)) {
            tmp.copyTo(dest, overwrite = true)
            tmp.delete()
        }
    }

    fun joinFiles(out: OutputStream, kind: String, files: List<File>) {
        if (kind == "wav") joinWav(out, files) else joinRaw(out, files)
    }

    private fun joinRaw(out: OutputStream, files: List<File>) {
        val buf = ByteArray(64 * 1024)
        for (f in files) {
            f.inputStream().use { input ->
                while (true) {
                    val n = input.read(buf)
                    if (n <= 0) break
                    out.write(buf, 0, n)
                }
            }
        }
        out.flush()
    }

    private class WavInfo(val fmt: ByteArray, val dataStart: Long, val dataLen: Long)

    private fun readWavInfo(file: File): WavInfo {
        val raf = java.io.RandomAccessFile(file, "r")
        try {
            val len = raf.length()
            if (len < 12) throw IOException("WAV 文件损坏")
            val riff = ByteArray(12)
            raf.readFully(riff)
            if (String(riff, 0, 4, Charsets.US_ASCII) != "RIFF" || String(riff, 8, 4, Charsets.US_ASCII) != "WAVE") {
                throw IOException("WAV 文件损坏")
            }
            var pos = 12L
            var fmt: ByteArray? = null
            var dataStart = -1L
            var dataLen = -1L
            val head = ByteArray(8)
            while (pos + 8 <= len) {
                raf.seek(pos)
                raf.readFully(head)
                val id = String(head, 0, 4, Charsets.US_ASCII)
                val size = ByteBuffer.wrap(head, 4, 4).order(ByteOrder.LITTLE_ENDIAN).int.toLong()
                if (size < 0 || pos + 8 + size > len) break
                if (id == "fmt ") {
                    val b = ByteArray(size.toInt())
                    raf.readFully(b)
                    fmt = b
                } else if (id == "data") {
                    dataStart = pos + 8
                    dataLen = size
                }
                pos += 8 + size + (size and 1)
            }
            if (fmt == null || dataStart < 0 || dataLen < 0) throw IOException("WAV 缺少 fmt 或 data 块")
            return WavInfo(fmt, dataStart, dataLen)
        } finally {
            raf.close()
        }
    }

    private fun joinWav(out: OutputStream, files: List<File>) {
        val infos = files.map { readWavInfo(it) }
        val fmt = infos[0].fmt
        for (info in infos) {
            if (!info.fmt.contentEquals(fmt)) throw IOException("WAV 参数不一致，无法合并")
        }
        var dataLen = 0L
        infos.forEach { dataLen += it.dataLen }
        val header = ByteBuffer.allocate(12 + 8 + fmt.size + 8).order(ByteOrder.LITTLE_ENDIAN)
        header.put("RIFF".toByteArray(Charsets.US_ASCII))
        header.putInt((4 + 8 + fmt.size + 8 + dataLen).toInt())
        header.put("WAVE".toByteArray(Charsets.US_ASCII))
        header.put("fmt ".toByteArray(Charsets.US_ASCII))
        header.putInt(fmt.size)
        header.put(fmt)
        header.put("data".toByteArray(Charsets.US_ASCII))
        header.putInt(dataLen.toInt())
        out.write(header.array())
        val buf = ByteArray(64 * 1024)
        for (i in files.indices) {
            val info = infos[i]
            files[i].inputStream().use { input ->
                var skipped = 0L
                while (skipped < info.dataStart) {
                    val n = input.skip(info.dataStart - skipped)
                    if (n <= 0) break
                    skipped += n
                }
                var remaining = info.dataLen
                while (remaining > 0) {
                    val n = input.read(buf, 0, minOf(buf.size.toLong(), remaining).toInt())
                    if (n <= 0) break
                    out.write(buf, 0, n)
                    remaining -= n
                }
            }
        }
        out.flush()
    }
}
