package io.legado.app.voice

import android.annotation.SuppressLint
import android.content.SharedPreferences
import android.os.Bundle
import android.text.Editable
import android.text.InputType
import android.text.TextWatcher
import android.view.View
import android.text.TextUtils
import android.view.Gravity
import android.view.ViewGroup
import android.widget.BaseAdapter
import android.widget.EditText
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.TextView
import androidx.activity.viewModels
import androidx.appcompat.app.AlertDialog
import androidx.lifecycle.lifecycleScope
import androidx.preference.EditTextPreference
import androidx.preference.Preference
import io.legado.app.R
import io.legado.app.base.VMBaseActivity
import io.legado.app.constant.EventBus
import io.legado.app.data.appDb
import io.legado.app.databinding.ActivityVoiceSettingsBinding
import io.legado.app.lib.prefs.fragment.PreferenceFragment
import io.legado.app.lib.theme.accentColor
import io.legado.app.lib.theme.buttonDisabledColor
import io.legado.app.lib.theme.primaryColor
import io.legado.app.model.ReadAloud
import io.legado.app.ui.config.ConfigViewModel
import io.legado.app.utils.dpToPx
import io.legado.app.utils.getCompatColor
import io.legado.app.utils.postEvent
import io.legado.app.utils.setEdgeEffectColor
import io.legado.app.utils.toastOnUi
import io.legado.app.utils.viewbindingdelegate.viewBinding
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class VoiceSettingsActivity : VMBaseActivity<ActivityVoiceSettingsBinding, ConfigViewModel>() {

    override val binding by viewBinding(ActivityVoiceSettingsBinding::inflate)
    override val viewModel by viewModels<ConfigViewModel>()
    private var changed = false

    override fun onActivityCreated(savedInstanceState: Bundle?) {
        VoiceConfig.migrate()
        binding.titleBar.setNavigationOnClickListener {
            onBackPressedDispatcher.onBackPressed()
        }
        supportFragmentManager.addOnBackStackChangedListener {
            updateTitle()
        }
        if (savedInstanceState == null) {
            supportFragmentManager.beginTransaction()
                .replace(R.id.fragment_container, VoiceRootFragment())
                .commit()
        }
        updateTitle()
    }

    fun open(fragment: VoicePageFragment) {
        supportFragmentManager.beginTransaction()
            .replace(R.id.fragment_container, fragment)
            .addToBackStack(fragment.pageTitle)
            .commit()
    }

    fun markChanged(key: String?) {
        if (key == null) return
        if (key in RESTART_KEYS ||
            key.startsWith("default_") || key.startsWith("roles_") ||
            key.startsWith("book_cache_") || key.startsWith("book_analysis_")
        ) {
            changed = true
        }
    }

    private fun updateTitle() {
        val current = supportFragmentManager.findFragmentById(R.id.fragment_container) as? VoicePageFragment
        binding.titleBar.title = current?.pageTitle ?: "语音引擎"
    }

    override fun onDestroy() {
        if (changed && !isChangingConfigurations) {
            ReadAloud.syncReadAloudClass()
            postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
        }
        super.onDestroy()
    }

    companion object {
        private val RESTART_KEYS = setOf(
            "engine", "enabled", "analysis_enabled", "cache_enabled",
            "vh_engine", "vh_url", "vh_token", "mimo_key", "breeze_key", "deepseek_key"
        )
    }
}

abstract class VoicePageFragment(private val xmlRes: Int) : PreferenceFragment(),
    SharedPreferences.OnSharedPreferenceChangeListener {

    abstract val pageTitle: String

    protected val host: VoiceSettingsActivity?
        get() = activity as? VoiceSettingsActivity

    @SuppressLint("RestrictedApi")
    override fun onCreatePreferences(savedInstanceState: Bundle?, rootKey: String?) {
        preferenceManager.sharedPreferencesName = VoiceConfig.PREF_NAME
        addPreferencesFromResource(xmlRes)
        afterCreatePreferences()
    }

    protected open fun afterCreatePreferences() {}

    protected open fun upSummaries() {}

    protected open fun onPrefChanged(key: String?) {}

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        super.onViewCreated(view, savedInstanceState)
        listView.setEdgeEffectColor(primaryColor)
    }

    override fun onResume() {
        super.onResume()
        preferenceManager.sharedPreferences?.registerOnSharedPreferenceChangeListener(this)
        upSummaries()
    }

    override fun onPause() {
        preferenceManager.sharedPreferences?.unregisterOnSharedPreferenceChangeListener(this)
        super.onPause()
    }

    override fun onSharedPreferenceChanged(sharedPreferences: SharedPreferences?, key: String?) {
        host?.markChanged(key)
        onPrefChanged(key)
        upSummaries()
    }

    protected fun secretEdit(key: String) {
        findPreference<EditTextPreference>(key)?.setOnBindEditTextListener { editText ->
            editText.inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
        }
    }
}

fun voiceLabelOf(ns: String): String {
    val id = VoiceConfig.defaultVoiceFor(ns)
    if (id.isBlank()) return "未选择"
    return VoiceConfig.voices(ns).firstOrNull { it.id == id }?.name ?: id
}

private fun secretState(value: String): String = if (value.isBlank()) "未设置" else "已设置"

class VoiceRootFragment : VoicePageFragment(R.xml.pref_voice_settings) {

    override val pageTitle = "语音引擎"

    override fun afterCreatePreferences() {
        findPreference<Preference>("analysis_enabled")?.setOnPreferenceChangeListener { _, newValue ->
            if (newValue == true && !VoiceConfig.hasDeepSeek()) {
                context?.toastOnUi("请先在引擎配置中填写 DeepSeek API Key")
                false
            } else {
                true
            }
        }
    }

    override fun upSummaries() {
        findPreference<Preference>("defaultEngine")?.summary =
            if (VoiceConfig.enabled) VoiceConfig.label() else "系统朗读"
        findPreference<Preference>("navVoices")?.summary = voiceLabelOf(VoiceConfig.ns())
        findPreference<Preference>("navEngine")?.summary = "引擎参数与 DeepSeek"
        findPreference<Preference>("navCache")?.summary = "统计中…"
        viewLifecycleOwner.lifecycleScope.launch {
            val size = withContext(Dispatchers.IO) { VoiceManager.totalCacheSize() }
            if (!isAdded) return@launch
            findPreference<Preference>("navCache")?.summary =
                if (size > 0) VoiceManager.formatCacheSize(size) else "暂无缓存"
        }
    }

    override fun onPreferenceTreeClick(preference: Preference): Boolean {
        when (preference.key) {
            "defaultEngine" -> pickEngine()
            "navVoices" -> host?.open(VoicePlatformsFragment())
            "navEngine" -> host?.open(VoiceEngineFragment())
            "navCache" -> host?.open(VoiceCacheFragment())
            else -> return super.onPreferenceTreeClick(preference)
        }
        return true
    }

    private fun pickEngine() {
        val ctx = context ?: return
        val labels = arrayOf("系统朗读", "MiMo", "BreezeTTS", "VoiceHub")
        val current = when {
            !VoiceConfig.enabled -> 0
            VoiceConfig.engine == "mimo" -> 1
            VoiceConfig.engine == "breeze" -> 2
            else -> 3
        }
        AlertDialog.Builder(ctx)
            .setTitle("朗读引擎")
            .setSingleChoiceItems(labels, current) { dialog, which ->
                when (which) {
                    0 -> VoiceConfig.enabled = false
                    1 -> {
                        VoiceConfig.enabled = true
                        VoiceConfig.engine = "mimo"
                    }

                    2 -> {
                        VoiceConfig.enabled = true
                        VoiceConfig.engine = "breeze"
                    }

                    else -> {
                        VoiceConfig.enabled = true
                        VoiceConfig.engine = "voicehub"
                    }
                }
                upSummaries()
                dialog.dismiss()
            }
            .setNegativeButton("取消", null)
            .show()
    }
}

class VoiceEngineFragment : VoicePageFragment(R.xml.pref_voice_engine) {

    override val pageTitle = "引擎配置"

    private var engineFetchJob: Job? = null
    private var engineLoading: AlertDialog? = null
    private var engineDialog: AlertDialog? = null
    private var testRunning = false

    override fun onDestroyView() {
        engineFetchJob?.cancel()
        engineDialog?.dismiss()
        engineDialog = null
        engineLoading?.dismiss()
        engineLoading = null
        super.onDestroyView()
    }

    override fun afterCreatePreferences() {
        secretEdit("vh_token")
        secretEdit("mimo_key")
        secretEdit("breeze_key")
        secretEdit("deepseek_key")
    }

    override fun onPrefChanged(key: String?) {
        if (key == "deepseek_key" && VoiceConfig.analysisEnabled && !VoiceConfig.hasDeepSeek()) {
            VoiceConfig.analysisEnabled = false
            context?.toastOnUi("未配置 DeepSeek，已关闭按角色分音色")
        }
    }

    override fun upSummaries() {
        findPreference<Preference>("mimo_key")?.summary = secretState(VoiceConfig.mimoKey)
        findPreference<Preference>("breeze_key")?.summary = secretState(VoiceConfig.breezeKey)
        findPreference<Preference>("vh_url")?.summary = VoiceConfig.vhUrl.ifBlank { "未设置" }
        findPreference<Preference>("vh_token")?.summary = secretState(VoiceConfig.vhToken)
        findPreference<Preference>("vh_engine")?.summary = VoiceConfig.vhEngineLabel()
        findPreference<Preference>("vh_test")?.summary =
            if (testRunning) "测试中…" else "检查地址与令牌是否可用"
        findPreference<Preference>("deepseek_key")?.summary = secretState(VoiceConfig.deepseekKey)
        findPreference<Preference>("deepseek_model")?.summary = VoiceConfig.deepseekModel
    }

    override fun onPreferenceTreeClick(preference: Preference): Boolean {
        when (preference.key) {
            "vh_engine" -> {
                chooseVhEngine()
                return true
            }
            "vh_test" -> {
                testVhConnection()
                return true
            }
        }
        return super.onPreferenceTreeClick(preference)
    }

    private fun chooseVhEngine() {
        // 已有弹窗或加载框时忽略重复点击，避免请求返回后叠出多个选择框
        if (engineDialog?.isShowing == true || engineLoading?.isShowing == true) return
        val cached = VoiceConfig.vhEngines()
        if (cached.isNotEmpty()) {
            showVhEngineDialog(cached)
            refreshVhEngines(quiet = true)
        } else {
            refreshVhEngines(quiet = false)
        }
    }

    private fun refreshVhEngines(quiet: Boolean) {
        val ctx = context ?: return
        if (quiet && engineFetchJob?.isActive == true) return
        engineFetchJob?.cancel()
        val loading: AlertDialog? = if (quiet) {
            null
        } else {
            AlertDialog.Builder(ctx)
                .setTitle("获取引擎列表")
                .setMessage("正在连接 VoiceHub…")
                .setNegativeButton("取消") { _, _ -> engineFetchJob?.cancel() }
                .setOnCancelListener { engineFetchJob?.cancel() }
                .create()
                .also {
                    engineLoading = it
                    it.show()
                }
        }
        engineFetchJob = viewLifecycleOwner.lifecycleScope.launch {
            var engines: List<Pair<String, String>>? = null
            var error: String? = null
            try {
                engines = withContext(Dispatchers.IO) { VoiceEngines.fetchVoiceHubEngines() }
                VoiceConfig.saveVhEngines(engines)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = e.localizedMessage ?: "获取引擎失败"
            } finally {
                if (loading != null) {
                    if (loading.isShowing) loading.dismiss()
                    if (engineLoading === loading) engineLoading = null
                }
            }
            if (!isAdded) return@launch
            when {
                engines != null -> if (quiet) upSummaries() else showVhEngineDialog(engines)
                quiet -> Unit
                else -> {
                    ctx.toastOnUi(error ?: "获取引擎失败，可手动输入")
                    showVhEngineDialog(VoiceConfig.vhEngines())
                }
            }
        }
    }

    private fun showVhEngineDialog(engines: List<Pair<String, String>>) {
        val ctx = context ?: return
        if (engineDialog?.isShowing == true) return
        val labels = ArrayList<String>()
        val values = ArrayList<String?>()
        labels.add("自动")
        values.add("auto")
        engines.forEach { (key, label) ->
            labels.add(if (label == key) key else "$label（$key）")
            values.add(key)
        }
        labels.add("刷新列表…")
        values.add("__refresh__")
        labels.add("手动输入…")
        values.add(null)
        val current = VoiceConfig.vhEngineKey()
        val checked = values.indexOf(current).let { if (it < 0) 0 else it }
        val dialog = AlertDialog.Builder(ctx)
            .setTitle("VoiceHub 引擎")
            .setSingleChoiceItems(labels.toTypedArray(), checked) { d, which ->
                val value = values[which]
                d.dismiss()
                when (value) {
                    "__refresh__" -> refreshVhEngines(quiet = false)
                    null -> manualVhEngine()
                    else -> {
                        VoiceConfig.vhEngine = value
                        upSummaries()
                    }
                }
            }
            .setNegativeButton("取消", null)
            .create()
        dialog.setOnDismissListener {
            if (engineDialog === dialog) engineDialog = null
        }
        engineDialog = dialog
        dialog.show()
    }

    private fun testVhConnection() {
        if (testRunning) return
        val ctx = context ?: return
        if (VoiceConfig.vhUrl.isBlank()) {
            ctx.toastOnUi("请先填写 VoiceHub 地址")
            return
        }
        testRunning = true
        upSummaries()
        viewLifecycleOwner.lifecycleScope.launch {
            try {
                val engines = withContext(Dispatchers.IO) { VoiceEngines.fetchVoiceHubEngines() }
                VoiceConfig.saveVhEngines(engines)
                if (isAdded) context?.toastOnUi("连接正常，取到 ${engines.size} 个引擎")
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (isAdded) context?.toastOnUi(e.localizedMessage ?: "连接失败")
            } finally {
                testRunning = false
                if (isAdded) upSummaries()
            }
        }
    }

    private fun manualVhEngine() {
        val ctx = context ?: return
        val edit = EditText(ctx).apply {
            hint = "引擎 key"
            isSingleLine = true
            val current = VoiceConfig.vhEngineKey()
            if (current != "auto") setText(current)
            val pad = 16.dpToPx()
            setPadding(pad, pad / 2, pad, pad / 2)
        }
        AlertDialog.Builder(ctx)
            .setTitle("手动输入引擎")
            .setView(edit)
            .setPositiveButton("确定") { _, _ ->
                val value = edit.text?.toString()?.trim().orEmpty()
                VoiceConfig.vhEngine = value.ifBlank { "auto" }
                upSummaries()
            }
            .setNegativeButton("取消", null)
            .show()
    }
}

class VoicePlatformsFragment : VoicePageFragment(R.xml.pref_voice_platforms) {

    override val pageTitle = "默认音色"

    override fun upSummaries() {
        val engineKey = VoiceConfig.vhEngineKey()
        findPreference<Preference>("plat_mimo")?.summary = voiceLabelOf("mimo")
        findPreference<Preference>("plat_breeze")?.summary = voiceLabelOf("breeze")
        val vh = findPreference<Preference>("plat_voicehub")
        vh?.title = "VoiceHub · ${VoiceConfig.vhEngineLabel()}"
        vh?.summary = voiceLabelOf("voicehub:$engineKey")
    }

    override fun onPreferenceTreeClick(preference: Preference): Boolean {
        when (preference.key) {
            "plat_mimo" -> host?.open(VoicePlatformFragment.newInstance("mimo"))
            "plat_breeze" -> host?.open(VoicePlatformFragment.newInstance("breeze"))
            "plat_voicehub" -> host?.open(
                VoicePlatformFragment.newInstance("voicehub:${VoiceConfig.vhEngineKey()}")
            )

            else -> return super.onPreferenceTreeClick(preference)
        }
        return true
    }
}

class VoicePlatformFragment : VoicePageFragment(R.xml.pref_voice_platform) {

    private var fetching = false

    private val ns: String
        get() = arguments?.getString(ARG_NS) ?: "mimo"

    override val pageTitle: String
        get() = when {
            ns.startsWith("voicehub:") -> {
                val engine = if (ns == "voicehub:auto") "自动" else ns.substringAfter(':')
                "VoiceHub · $engine 音色"
            }

            ns == "breeze" -> "BreezeTTS 音色"
            else -> "MiMo 音色"
        }

    override fun upSummaries() {
        findPreference<Preference>("default_voice")?.summary = voiceLabelOf(ns)
        findPreference<Preference>("fetch_voices")?.let {
            it.isEnabled = !fetching
            it.summary = if (fetching) "拉取中…" else "从平台获取音色名称"
        }
    }

    override fun onPreferenceTreeClick(preference: Preference): Boolean {
        when (preference.key) {
            "default_voice" -> {
                val ctx = context ?: return true
                showVoicePicker(ctx, ns) { upSummaries() }
                return true
            }

            "fetch_voices" -> {
                fetchVoices()
                return true
            }

        }
        return super.onPreferenceTreeClick(preference)
    }

    private fun fetchVoices() {
        if (fetching) return
        fetching = true
        upSummaries()
        viewLifecycleOwner.lifecycleScope.launch {
            try {
                val list = withContext(Dispatchers.IO) { VoiceEngines.fetchVoices(ns) }
                if (list.isEmpty()) {
                    if (isAdded) context?.toastOnUi("未取到音色")
                } else {
                    VoiceConfig.saveVoices(ns, list)
                    if (list.none { it.id == VoiceConfig.defaultVoiceFor(ns) }) {
                        VoiceConfig.setDefaultVoice(ns, list[0].id)
                    }
                    if (isAdded) context?.toastOnUi("已保存 ${list.size} 个音色")
                }
            } catch (e: Exception) {
                if (isAdded) context?.toastOnUi(e.localizedMessage ?: "拉取音色失败")
            } finally {
                fetching = false
                if (isAdded) upSummaries()
            }
        }
    }

    companion object {
        private const val ARG_NS = "ns"

        fun newInstance(ns: String): VoicePlatformFragment = VoicePlatformFragment().apply {
            arguments = Bundle().apply { putString(ARG_NS, ns) }
        }
    }
}
private const val HINT_NO_VOICES = "尚未拉取音色：请到「默认音色」页点「拉取音色」"

private class VoicePickerRow(val title: TextView, val mark: TextView, val star: ImageView)

fun showVoicePicker(ctx: android.content.Context, ns: String, onSelected: (() -> Unit)? = null) {
    val pad = 16.dpToPx()
    val root = LinearLayout(ctx).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(pad, pad / 2, pad, 0)
    }
    val search = EditText(ctx).apply {
        hint = "搜索音色或输入音色 ID"
        isSingleLine = true
    }
    val listView = ListView(ctx).apply {
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            360.dpToPx()
        )
    }
    root.addView(search)
    root.addView(listView)
    val labels = ArrayList<String>()
    val ids = ArrayList<String?>()
    val current = VoiceConfig.defaultVoiceFor(ns)
    var refresh: () -> Unit = {}
    var pick: (Int) -> Unit = {}
    val adapter = object : BaseAdapter() {
        override fun getCount(): Int = labels.size
        override fun getItem(position: Int): Any = labels[position]
        override fun getItemId(position: Int): Long = position.toLong()
        override fun getView(position: Int, convertView: View?, parent: ViewGroup): View {
            val row: LinearLayout
            val holder: VoicePickerRow
            if (convertView is LinearLayout && convertView.tag is VoicePickerRow) {
                row = convertView
                holder = convertView.tag as VoicePickerRow
            } else {
                row = LinearLayout(ctx).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                    minimumHeight = 48.dpToPx()
                    setPadding(16.dpToPx(), 0, 8.dpToPx(), 0)
                }
                val title = TextView(ctx).apply {
                    textSize = 16f
                    maxLines = 1
                    ellipsize = TextUtils.TruncateAt.END
                    layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                }
                val mark = TextView(ctx).apply {
                    textSize = 12f
                    setTextColor(ctx.accentColor)
                    setPadding(0, 0, 8.dpToPx(), 0)
                }
                val star = ImageView(ctx).apply {
                    layoutParams = LinearLayout.LayoutParams(40.dpToPx(), 40.dpToPx())
                    scaleType = ImageView.ScaleType.CENTER
                }
                row.addView(title)
                row.addView(mark)
                row.addView(star)
                holder = VoicePickerRow(title, mark, star)
                row.tag = holder
            }
            val label = labels[position]
            val voiceId = ids[position]
            holder.title.text = label
            if (voiceId == null && label == HINT_NO_VOICES) {
                holder.title.setTextColor(ctx.getCompatColor(R.color.secondaryText))
                holder.mark.visibility = View.GONE
                holder.star.visibility = View.GONE
                holder.star.setOnClickListener(null)
                return row
            }
            holder.title.setTextColor(ctx.getCompatColor(R.color.primaryText))
            holder.mark.visibility = if (voiceId != null && voiceId == current) View.VISIBLE else View.GONE
            holder.mark.text = "当前"
            if (voiceId != null) {
                val favored = VoiceConfig.isFavorite(ns, voiceId)
                holder.star.visibility = View.VISIBLE
                holder.star.setImageResource(if (favored) R.drawable.ic_star else R.drawable.ic_star_border)
                holder.star.setColorFilter(if (favored) ctx.accentColor else ctx.buttonDisabledColor)
                holder.star.contentDescription = if (favored) "取消收藏" else "收藏"
                holder.star.setOnClickListener {
                    VoiceConfig.toggleFavorite(ns, voiceId)
                    refresh()
                }
            } else {
                holder.star.visibility = View.GONE
                holder.star.setOnClickListener(null)
            }
            return row
        }
    }
    listView.adapter = adapter
    listView.setOnItemClickListener { _, _, position, _ -> pick(position) }
    refresh = {
        val q = search.text?.toString()?.trim().orEmpty()
        val voices = VoiceConfig.orderedVoices(ns)
        labels.clear()
        ids.clear()
        if (q.isBlank() && voices.isEmpty()) {
            labels.add(HINT_NO_VOICES)
            ids.add(null)
        }
        if (q.isNotBlank() && voices.none { it.id == q || it.name == q }) {
            labels.add("使用输入值：$q")
            ids.add(null)
        }
        val filtered = if (q.isBlank()) voices else voices.filter {
            it.name.contains(q, ignoreCase = true) || it.id.contains(q, ignoreCase = true)
        }
        filtered.forEach {
            labels.add(it.name)
            ids.add(it.id)
        }
        adapter.notifyDataSetChanged()
    }
    search.addTextChangedListener(object : TextWatcher {
        override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
        override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) = Unit
        override fun afterTextChanged(s: Editable?) = refresh()
    })
    var dialog: AlertDialog? = null
    pick = { position ->
        val label = labels.getOrNull(position)
        val selected = ids.getOrNull(position)
        val voiceId = when {
            label == HINT_NO_VOICES -> null
            selected != null -> selected
            else -> {
                val q = search.text?.toString()?.trim().orEmpty()
                if (q.isBlank()) null else addManualVoice(ns, q)
            }
        }
        if (voiceId != null) {
            VoiceConfig.setDefaultVoice(ns, voiceId)
            onSelected?.invoke()
            postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
        }
        if (label != HINT_NO_VOICES) dialog?.dismiss()
    }
    refresh()
    dialog = AlertDialog.Builder(ctx)
        .setTitle("选择音色")
        .setView(root)
        .setNegativeButton("取消", null)
        .create()
    dialog.show()
}

fun addManualVoice(ns: String, raw: String): String? {
    val q = raw.trim()
    if (q.isBlank()) return null
    val list = VoiceConfig.voices(ns).toMutableList()
    val existing = list.firstOrNull { it.id == q || it.name == q }
    if (existing != null) return existing.id
    list.add(Voice(id = q, name = q))
    VoiceConfig.saveVoices(ns, list)
    return q
}

private data class CacheChapterChoice(val index: Int, val title: String, val size: Long)

class VoiceCacheFragment : VoicePageFragment(R.xml.pref_voice_cache) {

    override val pageTitle = "语音缓存"

    override fun upSummaries() {
        val pref = findPreference<Preference>("cacheByBook")
        pref?.summary = "统计中…"
        findPreference<Preference>("cacheClearAll")?.summary = "清除所有书籍的语音缓存"
        viewLifecycleOwner.lifecycleScope.launch {
            val size = withContext(Dispatchers.IO) { VoiceManager.totalCacheSize() }
            if (!isAdded) return@launch
            findPreference<Preference>("cacheByBook")?.summary =
                if (size > 0) "共 ${VoiceManager.formatCacheSize(size)}" else "暂无缓存"
        }
    }

    override fun onPreferenceTreeClick(preference: Preference): Boolean {
        when (preference.key) {
            "cacheByBook" -> showBookPicker()
            "cacheClearAll" -> confirmClearAll()
            else -> return super.onPreferenceTreeClick(preference)
        }
        return true
    }

    private fun showBookPicker() {
        val ctx = context ?: return
        viewLifecycleOwner.lifecycleScope.launch {
            val data = withContext(Dispatchers.IO) {
                val names = appDb.bookDao.all.associate { VoiceManager.bookKey(it) to it.name }
                VoiceManager.listBookCaches().map { it to (names[it.bookKey] ?: "未知书籍") }
            }
            if (!isAdded) return@launch
            if (data.isEmpty()) {
                ctx.toastOnUi("暂无语音缓存")
                return@launch
            }
            val labels = data.map { (cache, name) ->
                "$name · ${cache.chapterCount} 章 · ${VoiceManager.formatCacheSize(cache.size)}"
            }.toTypedArray()
            AlertDialog.Builder(ctx)
                .setTitle("选择书籍")
                .setItems(labels) { _, which ->
                    val (cache, name) = data[which]
                    showChapterPicker(cache.bookKey, name)
                }
                .setNegativeButton("取消", null)
                .show()
        }
    }

    private fun showChapterPicker(bookKey: String, bookName: String) {
        val ctx = context ?: return
        viewLifecycleOwner.lifecycleScope.launch {
            val items = withContext(Dispatchers.IO) {
                val book = appDb.bookDao.all.firstOrNull { VoiceManager.bookKey(it) == bookKey }
                val titles = if (book != null) {
                    appDb.bookChapterDao.getChapterList(book.bookUrl)
                        .filter { !it.isVolume }
                        .associate { it.index to it.title }
                } else {
                    emptyMap()
                }
                VoiceManager.listChapterCaches(bookKey).map { (index, size) ->
                    CacheChapterChoice(index, titles[index] ?: "第${index + 1}章", size)
                }
            }
            if (!isAdded) return@launch
            if (items.isEmpty()) {
                ctx.toastOnUi("本书没有语音缓存")
                return@launch
            }
            val labels = items.map {
                "${it.index + 1}. ${it.title}  ·  ${VoiceManager.formatCacheSize(it.size)}"
            }.toTypedArray()
            val checked = BooleanArray(items.size)
            AlertDialog.Builder(ctx)
                .setTitle(bookName)
                .setMultiChoiceItems(labels, checked) { _, which, isChecked ->
                    checked[which] = isChecked
                }
                .setPositiveButton("清除所选") { _, _ ->
                    val picked = items.filterIndexed { i, _ -> checked[i] }
                    if (picked.isEmpty()) {
                        ctx.toastOnUi("未选择章节")
                    } else {
                        clearAsync("已清除 ${picked.size} 章缓存") {
                            picked.forEach { VoiceManager.clearChapterCache(bookKey, it.index) }
                        }
                    }
                }
                .setNeutralButton("清除本书") { _, _ ->
                    clearAsync("已清除《$bookName》的语音缓存") {
                        VoiceManager.clearBookCache(bookKey)
                    }
                }
                .setNegativeButton("取消", null)
                .show()
        }
    }

    private fun confirmClearAll() {
        val ctx = context ?: return
        AlertDialog.Builder(ctx)
            .setTitle("清除全部缓存")
            .setMessage("将清除所有书籍的语音缓存，之后朗读需要重新合成。")
            .setPositiveButton("清除") { _, _ ->
                clearAsync("已清除全部语音缓存") {
                    VoiceManager.clearAllCache()
                }
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun clearAsync(message: String, block: () -> Unit) {
        val ctx = context ?: return
        viewLifecycleOwner.lifecycleScope.launch {
            withContext(Dispatchers.IO) { block() }
            if (!isAdded) return@launch
            ctx.toastOnUi(message)
            postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
            upSummaries()
        }
    }
}
