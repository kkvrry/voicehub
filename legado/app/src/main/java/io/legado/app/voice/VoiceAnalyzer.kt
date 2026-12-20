package io.legado.app.voice

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.atomic.AtomicReference

data class Speech(val speaker: String, val emotion: String)

object VoiceAnalyzer {
    private const val BASE = "https://api.deepseek.com"
    private val requestScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    private class HttpStatusException(val status: Int, message: String) : IOException(message)

    val EMOTIONS = listOf(
        "开心", "悲伤", "愤怒", "恐惧", "惊讶", "兴奋", "委屈", "平静", "冷漠",
        "怅然", "欣慰", "无奈", "愧疚", "释然", "嫉妒", "厌倦", "忐忑", "动情", "害羞", "疑惑",
        "失望", "担忧", "严肃", "轻蔑", "恳求", "得意", "撒娇"
    )

    private fun buildPrompt(
        bookTitle: String,
        chapterTitle: String,
        chapterText: String,
        rowsJson: String,
        allowedText: String
    ): String = buildString {
        append("本次要分析的书是《").append(bookTitle).append("》，章节是《").append(chapterTitle).append("》。\n\n")
        append("下面给出正文上下文，以及其中需要标注的对白。请结合上下文判断每句对白是谁说的，并标注情绪。\n")
        append("规则：\n")
        append("1. 只处理给出的对白：不新增、不修改原文。\n")
        append("2. 说话人只填姓名或称谓；上下文里没有线索时填「未知」。\n")
        append("3. 情绪取值：").append(allowedText).append("。\n")
        append("4. 只输出 JSON：{\"rows\":[[0,\"老人\",\"平静\",\"你来了\"]]}\n")
        append("   每行四项：对白编号、说话人、情绪、原文开头 6 个字（照抄，用来核对编号）。\n\n")
        append("正文上下文：\n")
        append(chapterText).append("\n\n")
        append("对白：\n")
        append(rowsJson)
    }

    suspend fun analyze(
        bookTitle: String,
        chapterTitle: String,
        chapterText: String,
        items: List<Pair<Int, String>>,
        emotions: List<String> = EMOTIONS
    ): Map<Int, Speech> = withContext(Dispatchers.IO) {
        val allowed = emotions.ifEmpty { EMOTIONS }
        val allowedText = allowed.joinToString("、")
        val out = LinkedHashMap<Int, Speech>()
        for (chunk in items.chunked(80)) {
            currentCoroutineContext().ensureActive()
            out.putAll(requestChunk(bookTitle, chapterTitle, chapterText, chunk, allowed, allowedText))
        }
        out
    }

    /** 单个分块：可重试错误重试一次（退避 2s），仍失败才按条目数拆半；4xx 鉴权/参数错直接抛出 */
    private suspend fun requestChunk(
        bookTitle: String,
        chapterTitle: String,
        chapterText: String,
        items: List<Pair<Int, String>>,
        allowed: List<String>,
        allowedText: String
    ): Map<Int, Speech> {
        currentCoroutineContext().ensureActive()
        if (VoiceConfig.deepseekKey.isBlank()) throw IOException("未填写 DeepSeek Key")
        var lastError: Exception? = null
        for (attempt in 0 until 2) {
            currentCoroutineContext().ensureActive()
            if (attempt > 0) delay(2_000)
            try {
                return requestChunkOnce(bookTitle, chapterTitle, chapterText, items, allowed, allowedText)
            } catch (e: CancellationException) {
                throw e
            } catch (e: HttpStatusException) {
                val retryable = e.status == 408 || e.status == 429 || e.status >= 500
                if (!retryable) throw e
                lastError = e
            } catch (e: Exception) {
                lastError = e
            }
        }
        val error = lastError ?: IOException("角色分析失败")
        if (items.size > 12) {
            val mid = items.size / 2
            val merged = LinkedHashMap<Int, Speech>()
            merged.putAll(
                requestChunk(bookTitle, chapterTitle, chapterText, items.subList(0, mid), allowed, allowedText)
            )
            merged.putAll(
                requestChunk(bookTitle, chapterTitle, chapterText, items.subList(mid, items.size), allowed, allowedText)
            )
            return merged
        }
        throw error
    }

    private suspend fun requestChunkOnce(
        bookTitle: String,
        chapterTitle: String,
        chapterText: String,
        items: List<Pair<Int, String>>,
        allowed: List<String>,
        allowedText: String
    ): Map<Int, Speech> {
        val key = VoiceConfig.deepseekKey
        val payload = JSONArray()
        for ((idx, text) in items) {
            payload.put(JSONObject().put("i", idx).put("text", text))
        }
        val prompt = buildPrompt(bookTitle, chapterTitle, chapterText, payload.toString(), allowedText)
        val body = JSONObject().apply {
            put("model", VoiceConfig.deepseekModel)
            put("messages", JSONArray()
                .put(JSONObject().put("role", "system").put("content", "你是有声书配音脚本标注器，只输出 JSON。"))
                .put(JSONObject().put("role", "user").put("content", prompt)))
            put("response_format", JSONObject().put("type", "json_object"))
            put("temperature", 0.2)
            put("max_tokens", 4096)
            put("stream", false)
        }
        val raw = post("$BASE/chat/completions", key, body.toString())
        val json = JSONObject(raw)
        val choice = json.optJSONArray("choices")?.optJSONObject(0)
        val content = choice?.optJSONObject("message")?.optString("content").orEmpty()
        val finish = choice?.optString("finish_reason").orEmpty()
        if (content.isBlank() || finish == "length") throw IOException("分析结果不完整")
        return parse(content, items, allowed)
    }

    private fun parse(content: String, items: List<Pair<Int, String>>, allowed: List<String>): Map<Int, Speech> {
        val cleaned = content.trim().removePrefix("```json").removePrefix("```").removeSuffix("```").trim()
        val json = JSONObject(cleaned)
        val arr = json.optJSONArray("rows") ?: JSONArray()
        val byIdx = items.associateBy({ it.first }, { it.second })
        val out = LinkedHashMap<Int, Speech>()
        for (i in 0 until arr.length()) {
            val item = arr.opt(i)
            var idx = -1
            var speaker = ""
            var emotion = ""
            var echo = ""
            if (item is JSONArray) {
                if (item.length() >= 2) {
                    idx = item.optInt(0, -1)
                    speaker = item.optString(1)
                    emotion = item.optString(2)
                    echo = item.optString(3)
                }
            } else if (item is JSONObject) {
                idx = item.optInt("i", item.optInt("index", -1))
                speaker = item.optString("speaker")
                emotion = item.optString("emotion")
            }
            val text = byIdx[idx] ?: continue
            if (echo.isNotBlank() && text.isNotEmpty() && !text.contains(echo.trim().take(2))) continue
            val sp = speaker.trim().ifBlank { "未知" }
            val em = emotion.trim().let { if (it in allowed) it else "" }
            out[idx] = Speech(sp, em)
        }
        return out
    }

    private suspend fun post(url: String, key: String, body: String): String =
        suspendCancellableCoroutine { cont ->
            val connRef = AtomicReference<HttpURLConnection?>(null)
            val job = requestScope.launch {
                if (!cont.isActive) return@launch
                val result = runCatching {
                    val conn = URL(url).openConnection() as HttpURLConnection
                    connRef.set(conn)
                    try {
                        conn.requestMethod = "POST"
                        conn.connectTimeout = 15_000
                        conn.readTimeout = 180_000
                        conn.doOutput = true
                        conn.setRequestProperty("Content-Type", "application/json")
                        conn.setRequestProperty("Authorization", "Bearer ${key.trim()}")
                        conn.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
                        val code = conn.responseCode
                        val stream = if (code in 200..299) conn.inputStream else conn.errorStream
                        val text = stream?.use { it.readBytes() }?.toString(Charsets.UTF_8).orEmpty()
                        if (code !in 200..299) {
                            val msg = try {
                                val o = JSONObject(text).optJSONObject("error")
                                o?.optString("message").orEmpty().ifBlank { o?.optString("code").orEmpty() }
                            } catch (_: Exception) {
                                ""
                            }
                            throw HttpStatusException(code, "DeepSeek " + msg.ifBlank { "HTTP $code" })
                        }
                        text
                    } finally {
                        conn.disconnect()
                    }
                }
                if (cont.isActive) cont.resumeWith(result)
            }
            cont.invokeOnCancellation {
                runCatching { job.cancel() }
                runCatching { connRef.get()?.disconnect() }
            }
        }
}
