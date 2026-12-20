package io.legado.app.voice

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import splitties.init.appCtx

data class Voice(val id: String, val name: String, val note: String = "")

object VoiceConfig {
    const val PREF_NAME = "voicehub_prefs"
    private const val CHAT_MODEL = "deepseek-flash"
    private const val LEGACY_CHAT_MODEL = "deepseek-chat"
    private const val PREF_PREFETCH = "prefetch_paragraphs"
    const val DEFAULT_PREFETCH = 3
    const val MAX_PREFETCH = 8

    val MIMO_VOICES = listOf(
        Voice("mimo_default", "MiMo-默认"),
        Voice("冰糖", "冰糖"),
        Voice("茉莉", "茉莉"),
        Voice("苏打", "苏打"),
        Voice("白桦", "白桦"),
        Voice("Mia", "Mia"),
        Voice("Chloe", "Chloe"),
        Voice("Milo", "Milo"),
        Voice("Dean", "Dean"),
    )

    private val sp get() = appCtx.getSharedPreferences(PREF_NAME, Context.MODE_PRIVATE)

    var enabled: Boolean
        get() = sp.getBoolean("enabled", false)
        set(value) = sp.edit().putBoolean("enabled", value).apply()

    var engine: String
        get() = sp.getString("engine", "mimo")?.ifBlank { "mimo" } ?: "mimo"
        set(value) = sp.edit().putString("engine", value).apply()

    var vhUrl: String
        get() = sp.getString("vh_url", "").orEmpty()
        set(value) = sp.edit().putString("vh_url", value.trim()).apply()

    var vhToken: String
        get() = sp.getString("vh_token", "").orEmpty()
        set(value) = sp.edit().putString("vh_token", value.trim()).apply()

    var vhEngine: String
        get() = sp.getString("vh_engine", "").orEmpty()
        set(value) = sp.edit().putString("vh_engine", value.trim()).apply()

    var mimoKey: String
        get() = sp.getString("mimo_key", "").orEmpty()
        set(value) = sp.edit().putString("mimo_key", value.trim()).apply()

    var breezeKey: String
        get() = sp.getString("breeze_key", "").orEmpty()
        set(value) = sp.edit().putString("breeze_key", value.trim()).apply()

    var breezeLanguage: String
        get() = sp.getString("breeze_language", "zh").orEmpty()
        set(value) = sp.edit().putString("breeze_language", value.trim()).apply()

    var deepseekKey: String
        get() = sp.getString("deepseek_key", "").orEmpty()
        set(value) = sp.edit().putString("deepseek_key", value.trim()).apply()

    var deepseekModel: String
        get() {
            val value = sp.getString("deepseek_model", CHAT_MODEL).orEmpty().ifBlank { CHAT_MODEL }
            return if (value == LEGACY_CHAT_MODEL) CHAT_MODEL else value
        }
        set(value) = sp.edit().putString(
            "deepseek_model",
            value.trim().ifBlank { CHAT_MODEL }
        ).apply()

    fun migrate() {
        if (sp.getString("deepseek_model", "") == LEGACY_CHAT_MODEL) {
            sp.edit().putString("deepseek_model", CHAT_MODEL).apply()
        }
    }

    var analysisEnabled: Boolean
        get() = sp.getBoolean("analysis_enabled", false)
        set(value) = sp.edit().putBoolean("analysis_enabled", value).apply()

    var cacheEnabled: Boolean
        get() = sp.getBoolean("cache_enabled", true)
        set(value) = sp.edit().putBoolean("cache_enabled", value).apply()

    /** 听书时当前段之后预先合成的段数，0 表示只合成当前段 */
    var prefetchParagraphs: Int
        get() {
            val raw = sp.all[PREF_PREFETCH]
            val value = (raw as? String)?.toIntOrNull() ?: (raw as? Int) ?: DEFAULT_PREFETCH
            return value.coerceIn(0, MAX_PREFETCH)
        }
        set(value) = sp.edit()
            .putString(PREF_PREFETCH, value.coerceIn(0, MAX_PREFETCH).toString())
            .apply()

    fun hasDeepSeek(): Boolean = deepseekKey.isNotBlank()

    fun bookCacheEnabled(bookKey: String): Boolean {
        val key = "book_cache_$bookKey"
        return if (sp.contains(key)) sp.getBoolean(key, true) else cacheEnabled
    }

    fun setBookCacheEnabled(bookKey: String, enabled: Boolean) {
        sp.edit().putBoolean("book_cache_$bookKey", enabled).apply()
    }

    fun bookAnalysisEnabled(bookKey: String): Boolean {
        val key = "book_analysis_$bookKey"
        return if (sp.contains(key)) sp.getBoolean(key, true) else analysisEnabled
    }

    fun setBookAnalysisEnabled(bookKey: String, enabled: Boolean) {
        sp.edit().putBoolean("book_analysis_$bookKey", enabled).apply()
    }

    fun vhEngineKey(): String {
        val raw = vhEngine.trim()
        return if (raw.isBlank() || raw.equals("auto", ignoreCase = true)) "auto" else raw
    }

    fun vhEngineLabel(): String {
        val key = vhEngineKey()
        return if (key == "auto") "自动" else key
    }

    /** 上次拉取成功的 VoiceHub 引擎列表，供选择弹窗立即展示 */
    fun vhEngines(): List<Pair<String, String>> {
        val raw = sp.getString("vh_engines_cache", "").orEmpty()
        if (raw.isBlank()) return emptyList()
        return try {
            val arr = JSONArray(raw)
            (0 until arr.length()).mapNotNull { i ->
                val o = arr.optJSONObject(i) ?: return@mapNotNull null
                val key = o.optString("key")
                if (key.isBlank()) return@mapNotNull null
                key to o.optString("label").ifBlank { key }
            }
        } catch (_: Exception) {
            emptyList()
        }
    }

    fun saveVhEngines(engines: List<Pair<String, String>>) {
        val arr = JSONArray()
        engines.forEach { (key, label) -> arr.put(JSONObject().put("key", key).put("label", label)) }
        sp.edit().putString("vh_engines_cache", arr.toString()).apply()
    }

    /** 该引擎（按 ns）接受的情绪词表：来自音色接口的 value_choices；空表示无约束，用默认词表 */
    fun emotionsFor(ns: String): List<String> {
        val raw = sp.getString("emotions_$ns", "").orEmpty()
        if (raw.isBlank()) return emptyList()
        return try {
            val arr = JSONArray(raw)
            (0 until arr.length()).mapNotNull { i ->
                arr.optString(i).takeIf { s -> s.isNotBlank() }
            }
        } catch (_: Exception) {
            emptyList()
        }
    }

    fun saveEmotions(ns: String, list: List<String>) {
        val editor = sp.edit()
        if (list.isEmpty()) editor.remove("emotions_$ns") else editor.putString("emotions_$ns", JSONArray(list).toString())
        editor.apply()
    }

    fun ns(): String = when (engine) {
        "voicehub" -> "voicehub:${vhEngineKey()}"
        "breeze" -> "breeze"
        else -> "mimo"
    }

    fun label(): String = when (engine) {
        "voicehub" -> "VoiceHub·${vhEngineLabel()}"
        "breeze" -> "BreezeTTS"
        else -> "MiMo"
    }

    fun defaultVoiceFor(ns: String): String = sp.getString("default_$ns", "").orEmpty()

    fun defaultVoice(): String = defaultVoiceFor(ns())

    fun setDefaultVoice(ns: String, voiceId: String) =
        sp.edit().putString("default_$ns", voiceId).apply()

    fun voices(ns: String = ns()): List<Voice> {
        val raw = sp.getString("voices_$ns", "").orEmpty()
        if (raw.isNotBlank()) {
            try {
                val arr = JSONArray(raw)
                val list = ArrayList<Voice>()
                for (i in 0 until arr.length()) {
                    val o = arr.getJSONObject(i)
                    val id = o.optString("id")
                    if (id.isNotBlank()) list.add(Voice(id, o.optString("name").ifBlank { id }, o.optString("note")))
                }
                if (list.isNotEmpty()) return list
            } catch (_: Exception) {
            }
        }
        return emptyList()
    }

    fun saveVoices(ns: String, list: List<Voice>) {
        val arr = JSONArray()
        for (v in list) {
            arr.put(JSONObject().put("id", v.id).put("name", v.name).put("note", v.note))
        }
        sp.edit().putString("voices_$ns", arr.toString()).apply()
    }

    fun favorites(ns: String): Set<String> =
        sp.getStringSet("voice_fav_$ns", emptySet())?.toSet() ?: emptySet()

    fun isFavorite(ns: String, voiceId: String): Boolean = voiceId in favorites(ns)

    fun toggleFavorite(ns: String, voiceId: String): Boolean {
        val set = favorites(ns).toMutableSet()
        val added = if (voiceId in set) {
            set.remove(voiceId)
            false
        } else {
            set.add(voiceId)
            true
        }
        sp.edit().putStringSet("voice_fav_$ns", set).apply()
        return added
    }

    fun orderedVoices(ns: String): List<Voice> {
        val list = voices(ns)
        val fav = favorites(ns)
        if (fav.isEmpty()) return list
        return list.filter { it.id in fav } + list.filter { it.id !in fav }
    }

    fun roles(bookKey: String, ns: String = ns()): MutableMap<String, String> {
        val out = LinkedHashMap<String, String>()
        val raw = sp.getString("roles_${bookKey}_$ns", "").orEmpty()
        if (raw.isBlank()) return out
        try {
            val obj = JSONObject(raw)
            val keys = obj.keys()
            while (keys.hasNext()) {
                val k = keys.next()
                val v = obj.optString(k)
                if (v.isNotBlank()) out[k] = v
            }
        } catch (_: Exception) {
        }
        return out
    }

    fun setRole(bookKey: String, speaker: String, voiceId: String, ns: String = ns()) {
        val map = roles(bookKey, ns)
        if (voiceId.isBlank()) map.remove(speaker) else map[speaker] = voiceId
        val obj = JSONObject()
        map.forEach { (k, v) -> obj.put(k, v) }
        sp.edit().putString("roles_${bookKey}_$ns", obj.toString()).apply()
    }

    fun addSpeakers(bookKey: String, names: Collection<String>) {
        val key = "speakers_$bookKey"
        val old = sp.getStringSet(key, emptySet()) ?: emptySet()
        val next = LinkedHashSet(old)
        names.map { it.trim() }.filter { it.isNotBlank() && it != "未知" }.forEach { next.add(it) }
        if (next.size != old.size) sp.edit().putStringSet(key, next).apply()
    }

    fun knownSpeakers(bookKey: String): List<String> =
        (sp.getStringSet("speakers_$bookKey", emptySet()) ?: emptySet()).sorted()

    /** 当前本书发声配置签名：换引擎、默认音色、角色音色或分角色开关后变化，用于让已准备的章节失效 */
    fun soundSignature(bookKey: String, ns: String = ns()): String {
        val roles = roles(bookKey, ns).toSortedMap()
            .entries.joinToString("\u0001") { "${it.key}=${it.value}" }
        val analysisOn = bookAnalysisEnabled(bookKey) && hasDeepSeek()
        return "$ns\u0002${defaultVoiceFor(ns)}\u0002$analysisOn\u0002$roles"
    }

    fun isReady(): Boolean {
        val voice = defaultVoice()
        return voices().any { it.id == voice } && when (engine) {
            "voicehub" -> vhUrl.isNotBlank()
            "breeze" -> breezeKey.isNotBlank()
            else -> mimoKey.isNotBlank()
        }
    }

    fun summary(): String {
        if (!enabled) return "未启用"
        val d = defaultVoice()
        val voiceName = voices().firstOrNull { it.id == d }?.name ?: d.ifBlank { "未选音色" }
        return buildString {
            append(label())
            append(" · ")
            append(voiceName)
            if (analysisEnabled) append(" · 分角色")
            if (!cacheEnabled) append(" · 不缓存")
        }
    }
}
