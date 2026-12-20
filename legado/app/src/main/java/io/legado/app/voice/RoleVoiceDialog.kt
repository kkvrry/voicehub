package io.legado.app.voice

import android.content.Context
import androidx.appcompat.app.AlertDialog
import io.legado.app.constant.EventBus
import io.legado.app.data.entities.Book
import io.legado.app.utils.postEvent
import io.legado.app.utils.toastOnUi

object RoleVoiceDialog {
    fun show(ctx: Context, book: Book) {
        val bookKey = VoiceManager.bookKey(book)
        val ns = VoiceConfig.ns()
        val roles = VoiceConfig.roles(bookKey, ns)
        val speakers = LinkedHashSet<String>().apply {
            add("旁白")
            addAll(VoiceConfig.knownSpeakers(bookKey))
            addAll(roles.keys)
        }.toList()
        val voices = VoiceConfig.voices(ns)
        val labels = speakers.map { sp ->
            val vid = roles[sp]
            val vn = vid?.let { id -> voices.firstOrNull { it.id == id }?.name ?: id }
            "$sp  →  ${vn ?: "跟随默认"}"
        }.toTypedArray()
        AlertDialog.Builder(ctx)
            .setTitle("角色音色")
            .setItems(labels) { _, which ->
                pickVoice(ctx, book, bookKey, ns, speakers[which])
            }
            .setNegativeButton("关闭", null)
            .show()
    }

    private fun pickVoice(ctx: Context, book: Book, bookKey: String, ns: String, speaker: String) {
        val voices = VoiceConfig.voices(ns)
        if (voices.isEmpty()) {
            ctx.toastOnUi("请先在设置中配置语音引擎并拉取音色")
            return
        }
        val ids = ArrayList<String>().apply {
            add("")
            voices.forEach { add(it.id) }
        }
        val labels = ArrayList<String>().apply {
            add("跟随默认")
            voices.forEach { add(it.name) }
        }.toTypedArray()
        AlertDialog.Builder(ctx)
            .setTitle(speaker)
            .setItems(labels) { _, which ->
                VoiceConfig.setRole(bookKey, speaker, ids[which], ns)
                postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
                show(ctx, book)
            }
            .setNegativeButton("返回") { _, _ -> show(ctx, book) }
            .show()
    }
}
