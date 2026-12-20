package io.legado.app.voice

data class TextFrag(val text: String, val dialogue: Boolean)

object VoiceText {
    private const val ENDERS = "。；？！!?"
    private const val SENTENCE_MARKS = "。；！？!?…"
    private const val CLAUSE_BREAKS = "，、：,:"
    private const val CLOSERS = "”」』\"'’）)》"
    private val WORD = Regex("[\\w\\u4e00-\\u9fff]")
    private val QUOTES = listOf("“" to "”", "「" to "」", "『" to "』", "\"" to "\"")
    private const val MAX_CHARS = 200
    private const val MIN_NARRATION = 4

    fun splitParagraph(text: String): List<TextFrag> {
        val source = text.replace("\r\n", "\n").replace('\r', '\n').trim()
        if (source.isEmpty()) return emptyList()
        val pieces = splitWithQuotes(source)
        val rows = mutableListOf<TextFrag>()
        for (piece in packSentences(pieces)) rows.addAll(makeRows(piece))
        val merged = mutableListOf<TextFrag>()
        for (row in rows) {
            val last = merged.lastOrNull()
            val short = !row.dialogue && meaningfulLen(row.text) < MIN_NARRATION
            if (short && last != null && !last.dialogue && last.text.length + row.text.length <= MAX_CHARS) {
                merged[merged.size - 1] = last.copy(text = last.text + row.text)
            } else {
                merged.add(row)
            }
        }
        return merged
    }

    private fun prevChar(text: String, index: Int): Char? {
        var c = index - 1
        while (c >= 0 && text[c].isWhitespace()) c--
        return if (c >= 0) text[c] else null
    }

    private fun startsNewDialogue(text: String, index: Int): Boolean {
        val prev = prevChar(text, index) ?: return false
        return prev in CLAUSE_BREAKS
    }

    private fun quotedContent(text: String, open: Int, openSym: String, closeSym: String): Pair<String, Int>? {
        val inner = open + openSym.length
        val close = text.indexOf(closeSym, inner)
        if (close == -1) return null
        return text.substring(inner, close) to (close + closeSym.length)
    }

    private fun isQuotedTerm(text: String, open: Int, openSym: String, closeSym: String): Boolean {
        val found = quotedContent(text, open, openSym, closeSym) ?: return false
        val content = found.first
        val afterClose = found.second
        if (content.isEmpty()) return false
        if (content.any { it in ENDERS || it == '…' }) return false
        if (content.any { it in CLAUSE_BREAKS }) return false
        if (!WORD.matches(content.last().toString())) return false
        return afterClose < text.length
    }

    private fun isInlineEmphasis(text: String, open: Int, openSym: String, closeSym: String): Boolean {
        val prev = prevChar(text, open) ?: return false
        if (!WORD.matches(prev.toString())) return false
        val close = text.indexOf(closeSym, open + openSym.length)
        if (close == -1) return false
        var after = close + closeSym.length
        while (after < text.length && text[after].isWhitespace()) after++
        return after < text.length && WORD.matches(text[after].toString())
    }

    private fun isDialogue(text: String): Boolean {
        val value = text.trim()
        for ((open, close) in QUOTES) {
            if (value.startsWith(open) && value.indexOf(close, open.length) != -1) {
                return !isQuotedTerm(value, 0, open, close)
            }
        }
        return false
    }

    private fun absorbEnders(text: String, start: Int, buffer: StringBuilder, closers: List<String>): Int {
        var index = start
        val length = text.length
        while (true) {
            if (text.startsWith("……", index)) { buffer.append("……"); index += 2; continue }
            if (text.startsWith("…", index)) { buffer.append("…"); index += 1; continue }
            if (index < length && text[index] in ENDERS) { buffer.append(text[index]); index += 1; continue }
            if (index < length && text[index].isWhitespace()) { buffer.append(text[index]); index += 1; continue }
            val closer = closers.firstOrNull { text.startsWith(it, index) } ?: break
            buffer.append(closer); index += closer.length
        }
        return index
    }

    private fun splitWithQuotes(text: String): List<String> {
        val closers = QUOTES.filter { it.first != it.second }.map { it.second }
        val sentences = mutableListOf<String>()
        var buffer = StringBuilder()
        var inDialogue = false
        var closeSym = ""
        var index = 0
        val length = text.length
        while (index < length) {
            if (inDialogue) {
                if (closeSym.isNotEmpty() && text.startsWith(closeSym, index)) {
                    buffer.append(closeSym)
                    index += closeSym.length
                    index = absorbEnders(text, index, buffer, emptyList())
                    val sentence = buffer.toString().trim()
                    if (sentence.isNotEmpty()) sentences.add(sentence)
                    buffer = StringBuilder()
                    inDialogue = false
                    continue
                }
                buffer.append(text[index]); index++
                continue
            }
            val pair = QUOTES.firstOrNull { text.startsWith(it.first, index) }
            if (pair != null) {
                val openSym = pair.first
                val candidateClose = pair.second
                if (isInlineEmphasis(text, index, openSym, candidateClose) ||
                    isQuotedTerm(text, index, openSym, candidateClose) ||
                    (WORD.containsMatchIn(buffer) && !startsNewDialogue(text, index))
                ) {
                    buffer.append(openSym); index += openSym.length
                    continue
                }
                val head = buffer.toString().trim()
                if (head.isNotEmpty()) sentences.add(head)
                buffer = StringBuilder(openSym)
                index += openSym.length
                closeSym = candidateClose
                inDialogue = true
                continue
            }
            when {
                text.startsWith("……", index) -> { buffer.append("……"); index += 2 }
                text.startsWith("…", index) -> { buffer.append("…"); index += 1 }
                text[index] in ENDERS -> { buffer.append(text[index]); index += 1 }
                else -> { buffer.append(text[index]); index += 1; continue }
            }
            index = absorbEnders(text, index, buffer, closers)
            val sentence = buffer.toString().trim()
            if (sentence.isNotEmpty()) sentences.add(sentence)
            buffer = StringBuilder()
        }
        val tail = buffer.toString().trim()
        if (tail.isNotEmpty()) sentences.add(tail)
        return mergePunctOnly(sentences)
    }

    private fun mergePunctOnly(sentences: List<String>): List<String> {
        val merged = mutableListOf<String>()
        var pending = ""
        for (sentence in sentences) {
            if (!WORD.containsMatchIn(sentence)) {
                if (merged.isNotEmpty()) merged[merged.size - 1] += sentence else pending += sentence
                continue
            }
            merged.add(pending + sentence)
            pending = ""
        }
        if (pending.isNotEmpty()) {
            if (merged.isNotEmpty()) merged[merged.size - 1] += pending else merged.add(pending)
        }
        return merged
    }

    private fun sentenceUnits(text: String): List<String> {
        val units = mutableListOf<String>()
        val buffer = StringBuilder()
        var index = 0
        while (index < text.length) {
            val ch = text[index]
            buffer.append(ch); index++
            if (ch in SENTENCE_MARKS) {
                index = absorbEnders(text, index, buffer, CLOSERS.map { it.toString() })
                units.add(buffer.toString()); buffer.setLength(0)
            }
        }
        if (buffer.isNotEmpty()) units.add(buffer.toString())
        return units
    }

    private fun cutLongUnit(text: String, limit: Int): Pair<String, String> {
        val window = text.substring(0, maxOf(1, limit).coerceAtMost(text.length))
        var cut = -1
        for (mark in "，、；,; ") cut = maxOf(cut, window.lastIndexOf(mark))
        if (cut < 0) cut = window.length - 1
        return text.substring(0, cut + 1) to text.substring(cut + 1)
    }

    private fun wrapLong(text: String, limit: Int): List<String> {
        if (text.length <= limit) return listOf(text)
        val pieces = mutableListOf<String>()
        val buffer = StringBuilder()
        for (unitStart in sentenceUnits(text)) {
            var unit = unitStart
            while (unit.length > limit) {
                if (buffer.isNotBlank()) { pieces.add(buffer.toString().trim()); buffer.setLength(0) }
                val (head, rest) = cutLongUnit(unit, limit)
                if (head.isNotBlank()) pieces.add(head.trim())
                unit = rest
            }
            if (buffer.isNotEmpty() && buffer.length + unit.length > limit) {
                pieces.add(buffer.toString().trim()); buffer.setLength(0)
            }
            buffer.append(unit)
        }
        if (buffer.isNotBlank()) pieces.add(buffer.toString().trim())
        return mergePunctOnly(pieces)
    }

    private fun makeRows(text: String): List<TextFrag> {
        val value = text.trim()
        val dialogue = isDialogue(value)
        return wrapLong(value, MAX_CHARS).filter { it.isNotBlank() }.map { TextFrag(it.trim(), dialogue) }
    }

    private fun packSentences(pieces: List<String>): List<String> {
        if (pieces.isEmpty()) return emptyList()
        val kinds = pieces.map { isDialogue(it) }
        val packed = mutableListOf(pieces[0])
        for (i in 1 until pieces.size) {
            val joinable = !kinds[i] && !kinds[i - 1]
            if (joinable && packed.last().length + pieces[i].length <= MAX_CHARS) {
                packed[packed.size - 1] = packed.last() + pieces[i]
            } else {
                packed.add(pieces[i])
            }
        }
        return packed
    }

    private fun meaningfulLen(text: String): Int =
        text.count { it.isLetterOrDigit() || it == '_' || it in '\u4e00'..'\u9fff' }

    /** 截断兜底重发用：按句（过长再按逗号）拆成不超过 limit 字的片段 */
    fun splitForRetry(text: String, limit: Int = 60): List<String> =
        wrapLong(text.trim(), limit).filter { it.isNotBlank() }
}
