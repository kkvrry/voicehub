package io.legado.app.voice

import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.widget.SwitchCompat
import androidx.fragment.app.DialogFragment
import io.legado.app.constant.EventBus
import io.legado.app.help.coroutine.Coroutine
import io.legado.app.model.ReadAloud
import io.legado.app.model.ReadBook
import io.legado.app.service.BaseReadAloudService
import io.legado.app.utils.dpToPx
import io.legado.app.utils.postEvent
import io.legado.app.utils.toastOnUi

/**
 * 阅读页语音面板：切换朗读引擎、本书语音缓存与按角色分音色。
 */
class VoiceBookPanelDialog : DialogFragment() {

    override fun onCreateDialog(savedInstanceState: Bundle?): AlertDialog {
        val ctx = requireContext()
        val book = ReadBook.book ?: throw IllegalStateException("book is null")
        val bookKey = VoiceManager.bookKey(book)
        val pad = 20.dpToPx()
        val root = LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, 8.dpToPx(), pad, 8.dpToPx())
        }

        val engineTitle = TextView(ctx).apply {
            text = "朗读引擎"
            textSize = 16f
        }
        val engineValue = TextView(ctx).apply {
            textSize = 13f
            alpha = 0.7f
            gravity = Gravity.END
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        val voiceValue = TextView(ctx).apply {
            textSize = 13f
            alpha = 0.7f
            gravity = Gravity.END
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        fun refreshEngine() {
            engineValue.text = if (VoiceConfig.enabled) VoiceConfig.label() else "系统朗读"
        }
        fun refreshVoice() {
            voiceValue.text = voiceLabelOf(VoiceConfig.ns())
        }
        refreshEngine()
        refreshVoice()
        var refreshOnlineVisibility: () -> Unit = {}
        val engineRow = LinearLayout(ctx).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 12.dpToPx(), 0, 12.dpToPx())
            isClickable = true
            setOnClickListener {
                pickEngine(bookKey) {
                    refreshEngine()
                    refreshVoice()
                    refreshOnlineVisibility()
                }
            }
        }
        engineRow.addView(engineTitle)
        engineRow.addView(engineValue)
        root.addView(engineRow)

        val voiceTitle = TextView(ctx).apply {
            text = "默认音色"
            textSize = 16f
        }
        val voiceRow = LinearLayout(ctx).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 12.dpToPx(), 0, 12.dpToPx())
            isClickable = true
            setOnClickListener {
                showVoicePicker(ctx, VoiceConfig.ns()) {
                    refreshVoice()
                    postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
                }
            }
        }
        voiceRow.addView(voiceTitle)
        voiceRow.addView(voiceValue)
        root.addView(voiceRow)

        val redoTitle = TextView(ctx).apply {
            text = "重新合成当前段"
            textSize = 16f
        }
        val redoValue = TextView(ctx).apply {
            text = "清除本段并重读"
            textSize = 13f
            alpha = 0.7f
            gravity = Gravity.END
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        val redoRow = LinearLayout(ctx).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 12.dpToPx(), 0, 12.dpToPx())
            isClickable = true
            setOnClickListener {
                val textChapter = ReadBook.curTextChapter
                if (textChapter == null) {
                    ctx.toastOnUi("未打开章节")
                    return@setOnClickListener
                }
                val target = ReadBook.durChapterPos.coerceAtLeast(0)
                val paragraphs = textChapter.paragraphs
                var idx = textChapter.getParagraphNum(target + 1, false) - 1
                if (idx !in paragraphs.indices) {
                    idx = paragraphs.indexOfLast { it.chapterPosition <= target }
                }
                if (idx < 0) idx = 0
                val paraPos = paragraphs.getOrNull(idx)?.chapterPosition ?: target
                val chapterIndex = textChapter.chapter.index
                val appContext = ctx.applicationContext
                dismiss()
                Coroutine.async {
                    VoiceManager.clearParagraphCache(book, chapterIndex, idx)
                }.onSuccess {
                    postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
                    if (BaseReadAloudService.isRun) {
                        ReadAloud.play(appContext, true, chapterPos = paraPos)
                        appContext.toastOnUi("正在重新合成第${idx + 1}段")
                    } else {
                        appContext.toastOnUi("已清除第${idx + 1}段缓存，朗读时将重新合成")
                    }
                }
            }
        }
        redoRow.addView(redoTitle)
        redoRow.addView(redoValue)
        root.addView(redoRow)

        val cacheSwitch = SwitchCompat(ctx).apply {
            text = "保存语音缓存"
            textSize = 15f
            isChecked = VoiceConfig.bookCacheEnabled(bookKey)
            setPadding(0, 12.dpToPx(), 0, 12.dpToPx())
        }
        cacheSwitch.setOnCheckedChangeListener { _, checked ->
            VoiceConfig.setBookCacheEnabled(bookKey, checked)
            postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
        }
        root.addView(cacheSwitch)

        val analysisSwitch = SwitchCompat(ctx).apply {
            text = "按角色分音色"
            textSize = 15f
            isChecked = VoiceConfig.bookAnalysisEnabled(bookKey) && VoiceConfig.hasDeepSeek()
            setPadding(0, 12.dpToPx(), 0, 12.dpToPx())
        }
        analysisSwitch.setOnCheckedChangeListener { button, checked ->
            if (checked && !VoiceConfig.hasDeepSeek()) {
                button.isChecked = false
                ctx.toastOnUi("请先在引擎配置中填写 DeepSeek API Key")
                return@setOnCheckedChangeListener
            }
            VoiceConfig.setBookAnalysisEnabled(bookKey, checked)
            postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
        }
        root.addView(analysisSwitch)

        val onlineViews = listOf<View>(voiceRow, redoRow, cacheSwitch, analysisSwitch)
        refreshOnlineVisibility = {
            val vis = if (VoiceConfig.enabled) View.VISIBLE else View.GONE
            onlineViews.forEach { it.visibility = vis }
        }
        refreshOnlineVisibility()

        return AlertDialog.Builder(ctx)
            .setTitle("语音朗读")
            .setView(root)
            .setPositiveButton("关闭", null)
            .create()
    }

    private fun pickEngine(bookKey: String, onChanged: () -> Unit) {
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
                ReadAloud.syncReadAloudClass()
                postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
                onChanged()
                dialog.dismiss()
            }
            .setNegativeButton("取消", null)
            .show()
    }
}
