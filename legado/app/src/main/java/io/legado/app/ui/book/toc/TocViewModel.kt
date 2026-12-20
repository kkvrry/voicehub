package io.legado.app.ui.book.toc


import android.app.Application
import android.net.Uri
import androidx.lifecycle.MutableLiveData
import io.legado.app.R
import io.legado.app.base.BaseViewModel
import io.legado.app.constant.AppLog
import io.legado.app.data.appDb
import io.legado.app.data.entities.Book
import io.legado.app.exception.NoStackTraceException
import io.legado.app.help.book.BookHelp
import io.legado.app.model.ReadBook
import io.legado.app.model.localBook.LocalBook
import io.legado.app.service.BaseReadAloudService
import kotlinx.coroutines.delay
import io.legado.app.utils.FileDoc
import io.legado.app.utils.GSON
import io.legado.app.utils.createFileIfNotExist
import io.legado.app.utils.openOutputStream
import io.legado.app.utils.toastOnUi
import io.legado.app.utils.writeText
import io.legado.app.voice.VoiceManager

class TocViewModel(application: Application) : BaseViewModel(application) {
    var bookUrl: String = ""
    var bookData = MutableLiveData<Book>()
    var chapterListCallBack: ChapterListCallBack? = null
    var bookMarkCallBack: BookmarkCallBack? = null
    var searchKey: String? = null
    val editMode = MutableLiveData(false)
    val selectedIndexes = LinkedHashSet<Int>()

    fun setEditMode(enabled: Boolean) {
        if (editMode.value == enabled) return
        if (!enabled) selectedIndexes.clear()
        editMode.value = enabled
    }

    fun toggleSelected(index: Int) {
        if (!selectedIndexes.remove(index)) selectedIndexes.add(index)
    }

    data class ChapterDeleteResult(
        val removed: Int,
        val remaining: Int,
        val durChapterIndex: Int,
        val durChapterPos: Int
    )

    /** 删除所选章节并重排序号，同时迁移语音缓存、书签与阅读进度 */
    fun deleteChapters(
        book: Book,
        indexes: Set<Int>,
        onSuccess: (ChapterDeleteResult) -> Unit,
        onError: (String) -> Unit,
        onFinally: () -> Unit
    ) {
        execute {
            // 等朗读服务先停稳，避免它还在往旧章节目录写产物
            var waited = 0
            while (BaseReadAloudService.isRun && waited < 1500) {
                delay(50)
                waited += 50
            }
            // 目录页打开期间阅读进度可能已推进，以阅读页实时进度为准
            if (ReadBook.book?.bookUrl == book.bookUrl) {
                book.durChapterIndex = ReadBook.durChapterIndex
                book.durChapterPos = ReadBook.durChapterPos
                ReadBook.book?.durChapterTitle?.let { if (it.isNotBlank()) book.durChapterTitle = it }
            }
            val chapters = appDb.bookChapterDao.getChapterList(book.bookUrl)
            val remaining = chapters.filter { it.index !in indexes }
            if (remaining.isEmpty()) throw NoStackTraceException("至少保留一章")
            val mapping = LinkedHashMap<Int, Int>()
            remaining.forEachIndexed { newIndex, chapter ->
                mapping[chapter.index] = newIndex
            }
            val oldDurIndex = book.durChapterIndex
            val keptDur = mapping[oldDurIndex]
            val newDurIndex = keptDur ?: run {
                val before = mapping.keys.count { it < oldDurIndex }
                before.coerceIn(0, remaining.size - 1)
            }
            val newDurPos = if (keptDur != null) book.durChapterPos else 0
            remaining.forEachIndexed { index, chapter ->
                chapter.index = index
            }
            appDb.runInTransaction {
                appDb.bookChapterDao.delByBook(book.bookUrl)
                appDb.bookChapterDao.insert(*remaining.toTypedArray())
                appDb.bookmarkDao.getByBook(book.name, book.author).forEach { bookmark ->
                    val next = mapping[bookmark.chapterIndex]
                    if (next == null) {
                        appDb.bookmarkDao.delete(bookmark)
                    } else if (next != bookmark.chapterIndex) {
                        bookmark.chapterIndex = next
                        appDb.bookmarkDao.update(bookmark)
                    }
                }
                book.totalChapterNum = remaining.size
                book.durChapterIndex = newDurIndex
                book.durChapterPos = newDurPos
                remaining.getOrNull(newDurIndex)?.let { chapter ->
                    if (chapter.title.isNotBlank()) book.durChapterTitle = chapter.title
                }
                appDb.bookDao.update(book)
            }
            VoiceManager.remapChapterCaches(VoiceManager.bookKey(book), mapping)
            BookHelp.remapChapterCaches(book, mapping)
            ChapterDeleteResult(chapters.size - remaining.size, remaining.size, newDurIndex, newDurPos)
        }.onSuccess {
            onSuccess(it)
        }.onError {
            onError(it.localizedMessage?.takeIf { msg -> msg.isNotBlank() } ?: "删除失败")
        }.onFinally {
            onFinally()
        }
    }

    fun initBook(bookUrl: String) {
        this.bookUrl = bookUrl
        execute {
            appDb.bookDao.getBook(bookUrl)?.let {
                bookData.postValue(it)
            }
        }
    }

    fun upBookTocRule(book: Book, finally: () -> Unit) {
        execute {
            appDb.bookDao.update(book)
            LocalBook.getChapterList(book).let {
                book.latestChapterTime = System.currentTimeMillis()
                appDb.bookChapterDao.delByBook(book.bookUrl)
                appDb.bookChapterDao.insert(*it.toTypedArray())
                appDb.bookDao.update(book)
                // 章节重排后旧序号的状态与分析不再对应；音频按原文键保留
                VoiceManager.clearBookStates(VoiceManager.bookKey(book))
                bookData.postValue(book)
            }
        }.onFinally {
            finally.invoke()
        }
    }

    fun reverseToc(success: (book: Book) -> Unit) {
        execute {
            bookData.value?.apply {
                setReverseToc(!getReverseToc())
                val toc = appDb.bookChapterDao.getChapterList(bookUrl)
                val mapping = LinkedHashMap<Int, Int>()
                toc.forEachIndexed { oldIndex, chapter ->
                    mapping[chapter.index] = toc.size - 1 - oldIndex
                }
                val newToc = toc.reversed()
                newToc.forEachIndexed { index, bookChapter ->
                    bookChapter.index = index
                }
                durChapterIndex = mapping[durChapterIndex] ?: 0
                appDb.runInTransaction {
                    appDb.bookChapterDao.delByBook(bookUrl)
                    appDb.bookChapterDao.insert(*newToc.toTypedArray())
                    appDb.bookmarkDao.getByBook(name, author).forEach { bookmark ->
                        val next = mapping[bookmark.chapterIndex]
                        if (next != null && next != bookmark.chapterIndex) {
                            bookmark.chapterIndex = next
                            appDb.bookmarkDao.update(bookmark)
                        }
                    }
                    appDb.bookDao.update(this)
                }
                VoiceManager.remapChapterCaches(VoiceManager.bookKey(this), mapping)
                BookHelp.remapChapterCaches(this, mapping)
                bookData.postValue(this)
            }
        }.onSuccess {
            it?.let(success)
        }
    }

    fun startChapterListSearch(newText: String?) {
        chapterListCallBack?.upChapterList(newText)
    }

    fun startBookmarkSearch(newText: String?) {
        bookMarkCallBack?.upBookmark(newText)
    }

    fun saveBookmark(treeUri: Uri) {
        execute {
            val book = bookData.value
                ?: throw NoStackTraceException(context.getString(R.string.no_book))
            val fileName = "bookmark-${book.name} ${book.author}.json"
            val doc = FileDoc.fromUri(treeUri, true)
            doc.createFileIfNotExist(fileName).writeText(
                GSON.toJson(
                    appDb.bookmarkDao.getByBook(book.name, book.author)
                )
            )
        }.onError {
            AppLog.put("导出失败\n${it.localizedMessage}", it, true)
        }.onSuccess {
            context.toastOnUi("导出成功")
        }
    }

    fun saveBookmarkMd(treeUri: Uri) {
        execute {
            val book = bookData.value
                ?: throw NoStackTraceException(context.getString(R.string.no_book))
            val fileName = "bookmark-${book.name} ${book.author}.md"
            val treeDoc = FileDoc.fromUri(treeUri, true)
            val fileDoc = treeDoc.createFileIfNotExist(fileName)
                .openOutputStream()
                .getOrThrow()
            fileDoc.use { outputStream ->
                outputStream.write("## ${book.name} ${book.author}\n\n".toByteArray())
                appDb.bookmarkDao.getByBook(book.name, book.author).forEach {
                    outputStream.write("#### ${it.chapterName}\n\n".toByteArray())
                    outputStream.write("###### 原文\n ${it.bookText}\n\n".toByteArray())
                    outputStream.write("###### 摘要\n ${it.content}\n\n".toByteArray())
                }
            }
        }.onError {
            AppLog.put("导出失败\n${it.localizedMessage}", it, true)
        }.onSuccess {
            context.toastOnUi("导出成功")
        }
    }

    interface ChapterListCallBack {
        fun upChapterList(searchKey: String?)

        fun clearDisplayTitle()
    }

    interface BookmarkCallBack {
        fun upBookmark(searchKey: String?)
    }
}