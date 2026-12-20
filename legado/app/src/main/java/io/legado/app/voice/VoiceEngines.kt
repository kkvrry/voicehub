package io.legado.app.voice

import android.util.Base64
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.MalformedURLException
import java.net.URL
import java.net.URLEncoder
import java.util.concurrent.atomic.AtomicReference

object VoiceEngines {
    private const val MIMO_BASE = "https://api.xiaomimimo.com"
    private const val BREEZE_BASE = "https://api.breeze.blue"
    private const val CONNECT_TIMEOUT_MS = 10_000
    private const val READ_TIMEOUT_MS = 60_000
    private const val TTS_READ_TIMEOUT_MS = 120_000
    // 列表/设置类请求要即时反馈：短超时、不重试
    private const val LIST_CONNECT_TIMEOUT_MS = 4_000
    private const val LIST_READ_TIMEOUT_MS = 8_000

    /** 阻塞 HttpURLConnection 的可取消执行 scope（取消时 disconnect 打断读取） */
    private val requestScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    private class HttpStatusException(val status: Int, message: String) : IOException(message)

    private val MIMO_EMOTION = mapOf("中性" to "平静", "难过" to "悲伤", "生气" to "愤怒", "害怕" to "恐惧")

    suspend fun synthesize(ns: String, voiceId: String, text: String, emotion: String): ByteArray =
        withContext(Dispatchers.IO) {
            when (ns.substringBefore(':')) {
                "voicehub" -> voicehubTts(ns.substringAfter(':', "").ifBlank { VoiceConfig.vhEngineKey() }, voiceId, text, emotion)
                "mimo" -> mimoTts(voiceId, text, emotion)
                else -> breezeTts(voiceId, text, emotion)
            }
        }

    suspend fun fetchVoices(ns: String = VoiceConfig.ns()): List<Voice> = withContext(Dispatchers.IO) {
        when (ns.substringBefore(':')) {
            "voicehub" -> {
                val engine = ns.substringAfter(':', "").ifBlank { "auto" }
                if (engine.equals("auto", ignoreCase = true)) {
                    val list = voicehubAutoVoices()
                    VoiceConfig.saveEmotions(ns, emptyList())
                    list
                } else {
                    val headers = vhHeaders()
                    val path = "/api/v1/engines/${URLEncoder.encode(engine, "UTF-8")}/voices"
                    val obj = JSONObject(ByteArray2String(listVhRequest(path, "GET", headers)))
                    if (!obj.optBoolean("ok", true)) {
                        throw IOException(obj.optString("reason").ifBlank { "未取到音色" })
                    }
                    saveEmotionChoices(ns, obj)
                    val items = obj.optJSONArray("items") ?: JSONArray()
                    (0 until items.length()).map { i ->
                        val o = items.getJSONObject(i)
                        Voice(o.optString("id"), o.optString("name").ifBlank { o.optString("id") })
                    }.filter { it.id.isNotBlank() }
                }
            }

            "mimo" -> VoiceConfig.MIMO_VOICES
            else -> breezeVoices()
        }
    }

    private fun vhHeaders(): MutableMap<String, String> {
        val headers = mutableMapOf("Content-Type" to "application/json")
        if (VoiceConfig.vhToken.isNotBlank()) headers["X-VoiceHub-Token"] = VoiceConfig.vhToken
        return headers
    }

    /** 解析音色接口的 value_choices，缓存当前引擎接受的情绪词表（空词表 = 无约束） */
    private fun saveEmotionChoices(ns: String, obj: JSONObject) {
        val vc = obj.optJSONObject("value_choices") ?: return
        val arr = vc.optJSONArray("emotion")
        val list = if (arr == null) {
            emptyList()
        } else {
            (0 until arr.length()).mapNotNull { arr.optString(it).takeIf { s -> s.isNotBlank() } }
        }
        VoiceConfig.saveEmotions(ns, list)
    }

    /** 「自动」只聚合当前可用（available）的已启用本地引擎，并行拉取并标注来源引擎 */
    private suspend fun voicehubAutoVoices(): List<Voice> = coroutineScope {
        val headers = vhHeaders()
        val obj = JSONObject(ByteArray2String(listVhRequest("/api/v1/engines", "GET", headers)))
        val data = obj.optJSONArray("data") ?: JSONArray()
        val engines = ArrayList<Pair<String, String>>()
        for (i in 0 until data.length()) {
            val engine = data.getJSONObject(i)
            val key = engine.optString("key")
            if (key.isBlank()) continue
            if (!engine.optString("kind").equals("local", ignoreCase = true)) continue
            if (!engine.optBoolean("enabled", true)) continue
            if (!engine.optBoolean("available", true)) continue
            engines.add(key to engine.optString("label").ifBlank { key })
        }
        if (engines.isEmpty()) {
            throw IOException("没有可用的本地引擎：请在电脑端启动引擎后重试")
        }
        val lastError = AtomicReference<String?>(null)
        val results = engines.map { (key, label) ->
            async {
                try {
                    val path = "/api/v1/engines/${URLEncoder.encode(key, "UTF-8")}/voices"
                    val vo = JSONObject(ByteArray2String(listVhRequest(path, "GET", headers)))
                    if (!vo.optBoolean("ok", true)) {
                        lastError.set(vo.optString("reason").ifBlank { null } ?: lastError.get())
                        emptyList()
                    } else {
                        val items = vo.optJSONArray("items") ?: JSONArray()
                        val source = if (label.isBlank() || label == key) "" else " · $label"
                        (0 until items.length()).mapNotNull { j ->
                            val o = items.optJSONObject(j) ?: return@mapNotNull null
                            val id = o.optString("id")
                            if (id.isBlank()) null
                            else Voice(id, o.optString("name").ifBlank { id } + source)
                        }
                    }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: IOException) {
                    lastError.set(e.localizedMessage ?: lastError.get())
                    emptyList()
                }
            }
        }.awaitAll()
        val out = LinkedHashMap<String, Voice>()
        results.flatten().forEach { if (it.id !in out) out[it.id] = it }
        if (out.isEmpty()) throw IOException(lastError.get() ?: "未取到本地引擎音色")
        out.values.toList()
    }

    suspend fun fetchVoiceHubEngines(): List<Pair<String, String>> = withContext(Dispatchers.IO) {
        val headers = mutableMapOf("Content-Type" to "application/json")
        if (VoiceConfig.vhToken.isNotBlank()) headers["X-VoiceHub-Token"] = VoiceConfig.vhToken
        val obj = JSONObject(ByteArray2String(listVhRequest("/api/v1/engines", "GET", headers)))
        val data = obj.optJSONArray("data") ?: JSONArray()
        (0 until data.length()).map { i ->
            val o = data.getJSONObject(i)
            o.optString("key") to o.optString("label").ifBlank { o.optString("key") }
        }.filter { it.first.isNotBlank() }
    }

    private fun baseUrls(): List<String> {
        var raw = VoiceConfig.vhUrl.trim().trimEnd('/')
        if (raw.isBlank()) throw IOException("请先填写 VoiceHub 地址")
        if (!raw.contains("://")) raw = "http://$raw"
        val list = ArrayList<String>()
        list.add(raw)
        if (raw.startsWith("https://", true)) {
            val hostPort = raw.removePrefix("https://").substringBefore('/')
            val host = hostPort.substringBefore(':')
            val port = hostPort.substringAfter(':', "")
            // 仅本机与局域网地址允许回退明文；公网地址保持 https，避免令牌明文传输
            if (port != "443" && isPrivateHost(host)) {
                list.add("http://" + raw.substring(8))
            }
        }
        return list
    }

    private fun isPrivateHost(host: String): Boolean {
        val h = host.lowercase()
        if (h == "localhost" || h == "127.0.0.1" || h == "::1" || h == "[::1]") return true
        if (h.startsWith("10.") || h.startsWith("192.168.")) return true
        if (h.startsWith("172.")) {
            val second = h.substringAfter('.').substringBefore('.').toIntOrNull()
            if (second != null && second in 16..31) return true
        }
        return false
    }

    private suspend fun vhRequest(
        path: String,
        method: String,
        headers: Map<String, String>,
        body: String? = null,
        timeoutMs: Int = READ_TIMEOUT_MS,
        connectTimeoutMs: Int = CONNECT_TIMEOUT_MS,
        retries: Int = 2
    ): ByteArray {
        var lastError: Exception? = null
        for (base in baseUrls()) {
            try {
                return request(base + path, method, headers, body, timeoutMs, connectTimeoutMs, retries)
            } catch (e: CancellationException) {
                throw e
            } catch (e: IOException) {
                if (e is HttpStatusException) throw e
                if (e is MalformedURLException) {
                    throw IOException("VoiceHub 地址格式无效：${VoiceConfig.vhUrl}")
                }
                lastError = e
            }
        }
        val msg = lastError?.message.orEmpty()
        val friendly = if (msg.contains("TLS", true) || msg.contains("SSL", true) ||
            msg.contains("handshake", true) || msg.contains("Connection", true) ||
            msg.contains("connect", true) || msg.contains("timeout", true) ||
            msg.contains("timed out", true) || msg.contains("refused", true) ||
            msg.contains("reset", true) || msg.contains("Unable to resolve host", true)
        ) {
            "无法连接 VoiceHub，请检查地址与网络"
        } else {
            msg.ifBlank { "VoiceHub 连接失败" }
        }
        throw IOException(friendly)
    }

    /** 列表/设置类请求：短超时、不重试，失败立即返回供界面提示 */
    private suspend fun listVhRequest(
        path: String,
        method: String,
        headers: Map<String, String>,
        body: String? = null
    ): ByteArray = vhRequest(
        path, method, headers, body,
        timeoutMs = LIST_READ_TIMEOUT_MS,
        connectTimeoutMs = LIST_CONNECT_TIMEOUT_MS,
        retries = 0
    )

    private suspend fun voicehubTts(engineKey: String, voiceId: String, text: String, emotion: String): ByteArray {
        val headers = mutableMapOf("Content-Type" to "application/json")
        if (VoiceConfig.vhToken.isNotBlank()) headers["X-VoiceHub-Token"] = VoiceConfig.vhToken
        val body = JSONObject().apply {
            put("text", text)
            put("engine", engineKey)
            put("voice_id", voiceId)
            if (emotion.isNotBlank()) put("emotion", emotion)
        }
        return vhRequest("/api/v1/tts", "POST", headers, body.toString(), TTS_READ_TIMEOUT_MS)
    }

    private suspend fun mimoTts(voiceId: String, text: String, emotion: String): ByteArray {
        val key = VoiceConfig.mimoKey
        if (key.isBlank()) throw IOException("请先填写 MiMo Key")
        val style = MIMO_EMOTION[emotion] ?: emotion
        val content = if (style.isNotBlank()) "($style)$text" else text
        val body = JSONObject().apply {
            put("model", "mimo-v2.5-tts")
            put("messages", JSONArray().put(JSONObject().put("role", "assistant").put("content", content)))
            put("audio", JSONObject().put("format", "mp3").put("voice", voiceId))
            put("stream", false)
        }
        val headers = mapOf(
            "Content-Type" to "application/json",
            "Authorization" to "Bearer $key",
            "api-key" to key
        )
        val raw = request("$MIMO_BASE/v1/chat/completions", "POST", headers, body.toString(), TTS_READ_TIMEOUT_MS)
        val json = try {
            JSONObject(raw.toString(Charsets.UTF_8))
        } catch (_: Exception) {
            null
        } ?: return raw
        val data = json.optJSONArray("choices")?.optJSONObject(0)?.optJSONObject("message")
            ?.optJSONObject("audio")?.optString("data").orEmpty()
        if (data.isBlank()) {
            val err = json.optJSONObject("error")?.optString("message").orEmpty()
            throw IOException(err.ifBlank { "MiMo 未返回音频" })
        }
        return Base64.decode(data.substringAfter(',', data), Base64.DEFAULT)
    }

    private suspend fun breezeTts(voiceId: String, text: String, emotion: String): ByteArray {
        val key = VoiceConfig.breezeKey
        if (key.isBlank()) throw IOException("请先填写 BreezeTTS Key")
        val body = JSONObject().put("text", text)
        if (emotion.isNotBlank()) body.put("instructions", "情绪：$emotion。")
        val headers = mapOf("Content-Type" to "application/json", "xi-api-key" to key)
        val url = "$BREEZE_BASE/v1/text-to-speech/${URLEncoder.encode(voiceId, "UTF-8")}" +
                "?output_format=mp3_24000_128&delivery=sync"
        return request(url, "POST", headers, body.toString(), TTS_READ_TIMEOUT_MS)
    }

    private suspend fun breezeVoices(): List<Voice> {
        val key = VoiceConfig.breezeKey
        if (key.isBlank()) throw IOException("请先填写 BreezeTTS Key")
        val headers = mapOf("xi-api-key" to key)
        val out = LinkedHashMap<String, Voice>()
        val language = VoiceConfig.breezeLanguage.trim()
        val langPart = if (language.isNotBlank()) {
            "&language_code=${URLEncoder.encode(language, "UTF-8")}"
        } else {
            ""
        }
        var token = ""
        var page = 1
        while (page <= 5 && out.size < 500) {
            val query = if (token.isNotBlank()) {
                "page_size=100&next_page_token=${URLEncoder.encode(token, "UTF-8")}$langPart"
            } else {
                "page_size=100&page=$page$langPart"
            }
            val obj = JSONObject(
                ByteArray2String(
                    request(
                        "$BREEZE_BASE/v1/voices?$query", "GET", headers,
                        timeoutMs = LIST_READ_TIMEOUT_MS,
                        connectTimeoutMs = LIST_CONNECT_TIMEOUT_MS,
                        retries = 0
                    )
                )
            )
            val arr = obj.optJSONArray("voices") ?: JSONArray()
            for (i in 0 until arr.length()) {
                val o = arr.getJSONObject(i)
                val id = o.optString("voice_id")
                if (id.isNotBlank() && id !in out) {
                    out[id] = Voice(id, o.optString("name").ifBlank { id })
                }
            }
            if (!obj.optBoolean("has_more", false)) break
            token = obj.optString("next_page_token")
            if (token.isBlank()) break
            page++
        }
        return out.values.toList()
    }

    private fun ByteArray2String(bytes: ByteArray): String = String(bytes, Charsets.UTF_8)

    /**
     * 请求统一入口。超时、5xx、429 与连接失败重试两次（1s、3s 退避）；其余 4xx 不重试。
     */
    private suspend fun request(
        url: String,
        method: String,
        headers: Map<String, String>,
        body: String? = null,
        timeoutMs: Int = READ_TIMEOUT_MS,
        connectTimeoutMs: Int = CONNECT_TIMEOUT_MS,
        retries: Int = 2
    ): ByteArray {
        var attempt = 0
        while (true) {
            try {
                return requestOnce(url, method, headers, body, timeoutMs, connectTimeoutMs)
            } catch (e: CancellationException) {
                throw e
            } catch (e: IOException) {
                if (e is MalformedURLException) throw e
                val retryable = e !is HttpStatusException ||
                    e.status == 408 || e.status == 429 || e.status >= 500
                if (!retryable || attempt >= retries) throw e
                delay(if (attempt == 0) 1_000L else 3_000L)
                attempt++
            }
        }
    }

    /** 在 IO 线程执行阻塞请求；协程取消时 disconnect 打断读取 */
    private suspend fun requestOnce(
        url: String,
        method: String,
        headers: Map<String, String>,
        body: String?,
        timeoutMs: Int,
        connectTimeoutMs: Int
    ): ByteArray = suspendCancellableCoroutine { cont ->
        val connRef = AtomicReference<HttpURLConnection?>(null)
        val job = requestScope.launch {
            if (!cont.isActive) return@launch
            val result = runCatching {
                val conn = URL(url).openConnection() as HttpURLConnection
                connRef.set(conn)
                try {
                    conn.requestMethod = method
                    conn.connectTimeout = connectTimeoutMs
                    conn.readTimeout = timeoutMs
                    conn.useCaches = false
                    headers.forEach { (k, v) -> conn.setRequestProperty(k, v) }
                    if (body != null) {
                        conn.doOutput = true
                        conn.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
                    }
                    val code = conn.responseCode
                    val stream = if (code in 200..299) conn.inputStream else conn.errorStream
                    val bytes = stream?.use { it.readBytes() } ?: ByteArray(0)
                    if (code !in 200..299) throw HttpStatusException(code, errorText(code, bytes))
                    bytes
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

    private fun errorText(code: Int, bytes: ByteArray): String {
        val raw = ByteArray2String(bytes)
        val msg = try {
            extractError(JSONObject(raw), raw)
        } catch (_: Exception) {
            raw.take(160)
        }
        return "HTTP $code " + msg.trim()
    }

    private fun extractError(obj: JSONObject, raw: String): String {
        obj.optJSONObject("error")?.let { e ->
            val m = e.optString("message").ifBlank { e.optString("code") }
            if (m.isNotBlank()) return m
        }
        obj.optString("message").takeIf { it.isNotBlank() }?.let { return it }
        when (val detail = obj.opt("detail")) {
            is String -> if (detail.isNotBlank()) return detail
            is JSONArray -> {
                val parts = ArrayList<String>()
                for (i in 0 until detail.length()) {
                    val line = when (val item = detail.opt(i)) {
                        is JSONObject -> item.optString("msg").ifBlank { item.optString("message") }
                        is String -> item
                        else -> ""
                    }
                    if (line.isNotBlank()) parts.add(line)
                }
                if (parts.isNotEmpty()) return parts.joinToString("；")
            }
        }
        obj.optString("reason").takeIf { it.isNotBlank() }?.let { return it }
        return raw.take(160)
    }
}
