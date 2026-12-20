@file:Suppress("DEPRECATION")

package io.legado.app.ui.book.toc

import android.content.Intent
import android.os.Bundle
import android.view.Menu
import android.view.MenuItem
import android.view.MotionEvent
import android.widget.EditText
import androidx.activity.OnBackPressedCallback
import androidx.activity.viewModels
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.widget.SearchView
import androidx.fragment.app.Fragment
import androidx.fragment.app.FragmentPagerAdapter
import androidx.lifecycle.lifecycleScope
import com.google.android.material.tabs.TabLayout
import io.legado.app.R
import io.legado.app.base.VMBaseActivity
import io.legado.app.constant.EventBus
import io.legado.app.data.appDb
import io.legado.app.data.entities.Book
import io.legado.app.data.entities.BookChapter
import io.legado.app.databinding.ActivityChapterListBinding
import io.legado.app.help.book.isLocalTxt
import io.legado.app.help.config.AppConfig
import io.legado.app.lib.theme.accentColor
import io.legado.app.lib.theme.primaryTextColor
import io.legado.app.model.ReadAloud
import io.legado.app.model.ReadBook
import io.legado.app.service.BaseReadAloudService
import io.legado.app.service.VoiceTaskService
import io.legado.app.ui.about.AppLogDialog
import io.legado.app.ui.book.toc.rule.TxtTocRuleDialog
import io.legado.app.ui.file.HandleFileContract
import io.legado.app.ui.widget.dialog.WaitDialog
import io.legado.app.utils.*
import io.legado.app.utils.viewbindingdelegate.viewBinding
import io.legado.app.voice.RoleVoiceDialog
import io.legado.app.voice.VoiceConfig
import io.legado.app.voice.VoiceManager
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * 目录
 */
class TocActivity : VMBaseActivity<ActivityChapterListBinding, TocViewModel>(),
    TxtTocRuleDialog.CallBack {

    override val binding by viewBinding(ActivityChapterListBinding::inflate)
    override val viewModel by viewModels<TocViewModel>()

    private lateinit var tabLayout: TabLayout
    private var menu: Menu? = null
    private var searchView: SearchView? = null
    private val waitDialog by lazy { WaitDialog(this) }
    private var voiceTaskRunning = false
    private var voiceTaskDialog: AlertDialog? = null
    private var voiceTaskJob: Job? = null
    private var editBackCallback: OnBackPressedCallback? = null
    private val exportDir = registerForActivityResult(HandleFileContract()) {
        it.uri?.let { uri ->
            when (it.requestCode) {
                1 -> viewModel.saveBookmark(uri)
                2 -> viewModel.saveBookmarkMd(uri)
            }
        }
    }

    override fun onActivityCreated(savedInstanceState: Bundle?) {
        tabLayout = binding.titleBar.findViewById(R.id.tab_layout)
        tabLayout.isTabIndicatorFullWidth = false
        tabLayout.setSelectedTabIndicatorColor(accentColor)
        binding.viewPager.adapter = TabFragmentPageAdapter()
        tabLayout.setupWithViewPager(binding.viewPager)
        tabLayout.tabGravity = TabLayout.GRAVITY_CENTER
        tabLayout.addOnTabSelectedListener(object : TabLayout.OnTabSelectedListener {
            override fun onTabSelected(tab: TabLayout.Tab) {
                if (tab.position == 1) viewModel.setEditMode(false)
                invalidateOptionsMenu()
            }

            override fun onTabUnselected(tab: TabLayout.Tab?) = Unit
            override fun onTabReselected(tab: TabLayout.Tab?) = Unit
        })
        viewModel.bookData.observe(this) {
            menu?.setGroupVisible(R.id.menu_group_text, it.isLocalTxt)
        }
        editBackCallback = object : OnBackPressedCallback(false) {
            override fun handleOnBackPressed() {
                viewModel.setEditMode(false)
            }
        }.also { onBackPressedDispatcher.addCallback(this, it) }
        viewModel.editMode.observe(this) { editing ->
            editBackCallback?.isEnabled = editing
            if (editing) {
                searchView?.let { if (!it.isIconified) it.isIconified = true }
                viewModel.searchKey = null
                viewModel.chapterListCallBack?.upChapterList(null)
            }
            invalidateOptionsMenu()
        }
        intent.getStringExtra("bookUrl")?.let {
            viewModel.initBook(it)
        }
    }

    override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
        if (ev.action == MotionEvent.ACTION_DOWN) {
            currentFocus?.let {
                if (it is EditText) {
                    it.hideSoftInput()
                }
            }
        }
        return try {
            super.dispatchTouchEvent(ev)
        } catch (e: IllegalArgumentException) {
            e.printStackTrace()
            false
        }
    }

    override fun onCompatCreateOptionsMenu(menu: Menu): Boolean {
        menuInflater.inflate(R.menu.book_toc, menu)
        this.menu = menu
        val search = menu.findItem(R.id.menu_search)
        searchView = (search.actionView as SearchView).apply {
            applyTint(primaryTextColor)
            maxWidth = resources.displayMetrics.widthPixels
            onActionViewCollapsed()
            setOnCloseListener {
                tabLayout.visible()
                false
            }
            setOnSearchClickListener { tabLayout.gone() }
            setOnQueryTextListener(object : SearchView.OnQueryTextListener {
                override fun onQueryTextSubmit(query: String): Boolean {
                    viewModel.searchKey = query
                    return false
                }

                override fun onQueryTextChange(newText: String): Boolean {
                    viewModel.searchKey = newText
                    if (tabLayout.selectedTabPosition == 1) {
                        viewModel.startBookmarkSearch(newText)
                    } else {
                        viewModel.startChapterListSearch(newText)
                    }
                    return false
                }
            })
            setOnQueryTextFocusChangeListener { _, hasFocus ->
                if (!hasFocus) {
                    searchView?.isIconified = true
                }
            }
        }
        return super.onCompatCreateOptionsMenu(menu)
    }

    override fun onPrepareOptionsMenu(menu: Menu): Boolean {
        val tocTab = !::tabLayout.isInitialized || tabLayout.selectedTabPosition == 0
        val editing = viewModel.editMode.value == true
        menu.findItem(R.id.menu_search)?.isVisible = tocTab && !editing
        val iconColor = primaryTextColor
        menu.findItem(R.id.menu_toc_edit)?.let {
            it.isVisible = tocTab
            it.setTitle(if (editing) "完成" else "编辑")
            it.setIcon(if (editing) R.drawable.ic_check else R.drawable.ic_edit)
            it.icon?.setTintMutate(iconColor)
        }
        menu.findItem(R.id.menu_toc_delete)?.let {
            it.isVisible = tocTab && editing
            it.icon?.setTintMutate(iconColor)
        }
        return super.onPrepareOptionsMenu(menu)
    }

    override fun onMenuOpened(featureId: Int, menu: Menu): Boolean {
        if (tabLayout.selectedTabPosition == 1) {
            menu.setGroupVisible(R.id.menu_group_bookmark, true)
            menu.setGroupVisible(R.id.menu_group_toc, false)
            menu.setGroupVisible(R.id.menu_group_text, false)
        } else {
            menu.setGroupVisible(R.id.menu_group_bookmark, false)
            menu.setGroupVisible(R.id.menu_group_toc, true)
            menu.setGroupVisible(R.id.menu_group_text, viewModel.bookData.value?.isLocalTxt == true)
        }
        menu.findItem(R.id.menu_use_replace)?.isChecked =
            AppConfig.tocUiUseReplace
        menu.findItem(R.id.menu_split_long_chapter)?.isChecked =
            viewModel.bookData.value?.getSplitLongChapter() == true
        return super.onMenuOpened(featureId, menu)
    }

    override fun onCompatOptionsItemSelected(item: MenuItem): Boolean {
        when (item.itemId) {
            R.id.menu_toc_regex -> showDialogFragment(
                TxtTocRuleDialog(viewModel.bookData.value?.tocUrl)
            )

            R.id.menu_split_long_chapter -> {
                viewModel.bookData.value?.let { book ->
                    item.isChecked = !item.isChecked
                    book.setSplitLongChapter(item.isChecked)
                    upBookAndToc(book)
                }
            }

            R.id.menu_reverse_toc -> {
                viewModel.setEditMode(false)
                viewModel.reverseToc {
                    viewModel.chapterListCallBack?.upChapterList(searchView?.query?.toString())
                    setResult(RESULT_OK, Intent().apply {
                        putExtra("index", it.durChapterIndex)
                        putExtra("chapterPos", 0)
                    })
                }
            }

            R.id.menu_use_replace -> {
                AppConfig.tocUiUseReplace = !item.isChecked
                viewModel.chapterListCallBack?.clearDisplayTitle()
                viewModel.chapterListCallBack?.upChapterList(searchView?.query?.toString())
            }

            R.id.menu_export_bookmark -> exportDir.launch {
                requestCode = 1
            }

            R.id.menu_export_md -> exportDir.launch {
                requestCode = 2
            }

            R.id.menu_voice_cache_chapters -> chooseCacheChapters()
            R.id.menu_voice_role_voices -> viewModel.bookData.value?.let {
                RoleVoiceDialog.show(this, it)
            }
            R.id.menu_voice_export_chapter -> chooseExportChapters()
            R.id.menu_voice_export_book -> exportAllChapters()
            R.id.menu_voice_clear_cache -> chooseClearCacheChapters()

            R.id.menu_toc_edit -> {
                viewModel.setEditMode(viewModel.editMode.value != true)
            }

            R.id.menu_toc_delete -> confirmDeleteChapters()

            R.id.menu_log -> showDialogFragment<AppLogDialog>()
        }
        return super.onCompatOptionsItemSelected(item)
    }

    private fun chooseExportChapters() {
        val book = viewModel.bookData.value ?: return
        if (voiceTaskRunning) {
            toastOnUi("正在处理语音")
            return
        }
        lifecycleScope.launch {
            val chapters = withContext(Dispatchers.IO) {
                appDb.bookChapterDao.getChapterList(book.bookUrl)
            }.filter { !it.isVolume }
            if (chapters.isEmpty()) {
                toastOnUi("没有可导出的章节")
                return@launch
            }
            val titles = chapters.map { "${it.index + 1}. ${it.title}" }.toTypedArray()
            val checked = BooleanArray(chapters.size) { chapters[it].index == book.durChapterIndex }
            val alert = AlertDialog.Builder(this@TocActivity)
                .setTitle("选择要导出的章节")
                .setMultiChoiceItems(titles, checked) { _, which, isChecked ->
                    checked[which] = isChecked
                }
                .setPositiveButton("导出") { _, _ ->
                    val picked = chapters.filterIndexed { index, _ -> checked[index] }
                    if (picked.isEmpty()) {
                        toastOnUi("未选择章节")
                    } else {
                        exportChapters(book, picked)
                    }
                }
                .setNeutralButton("全选", null)
                .setNegativeButton("取消", null)
                .create()
            attachSelectAll(alert, checked)
            alert.show()
        }
    }

    private fun exportAllChapters() {
        val book = viewModel.bookData.value ?: return
        if (voiceTaskRunning) {
            toastOnUi("正在处理语音")
            return
        }
        lifecycleScope.launch {
            val chapters = withContext(Dispatchers.IO) {
                appDb.bookChapterDao.getChapterList(book.bookUrl)
            }.filter { !it.isVolume }
            if (chapters.isEmpty()) {
                toastOnUi("没有可导出的章节")
                return@launch
            }
            exportChapters(book, chapters)
        }
    }

    private fun chooseCacheChapters() {
        val book = viewModel.bookData.value ?: return
        if (voiceTaskRunning) {
            toastOnUi("正在处理语音")
            return
        }
        val bookKey = VoiceManager.bookKey(book)
        lifecycleScope.launch {
            val data = withContext(Dispatchers.IO) {
                val chapters = appDb.bookChapterDao.getChapterList(book.bookUrl).filter { !it.isVolume }
                val cached = VoiceManager.listChapterCaches(bookKey).map { it.first }.toSet()
                chapters to cached
            }
            val chapters = data.first
            val cachedIndexes = data.second
            if (chapters.isEmpty()) {
                toastOnUi("没有可缓存的章节")
                return@launch
            }
            val titles = chapters.map {
                val flag = if (it.index in cachedIndexes) "（已缓存）" else ""
                "${it.index + 1}. ${it.title}$flag"
            }.toTypedArray()
            val checked = BooleanArray(chapters.size) { chapters[it].index == book.durChapterIndex }
            val alert = AlertDialog.Builder(this@TocActivity)
                .setTitle("选择要缓存的章节")
                .setMultiChoiceItems(titles, checked) { _, which, isChecked ->
                    checked[which] = isChecked
                }
                .setPositiveButton("缓存") { _, _ ->
                    val picked = chapters.filterIndexed { index, _ -> checked[index] }
                    if (picked.isEmpty()) {
                        toastOnUi("未选择章节")
                    } else {
                        startCacheChapters(book, picked)
                    }
                }
                .setNeutralButton("全选", null)
                .setNegativeButton("取消", null)
                .create()
            attachSelectAll(alert, checked)
            alert.show()
        }
    }

    /** 多选对话框的中性按钮：在「全选 / 清空」间切换并同步勾选状态 */
    private fun attachSelectAll(alert: AlertDialog, checked: BooleanArray) {
        var all = false
        alert.setOnShowListener {
            val button = alert.getButton(AlertDialog.BUTTON_NEUTRAL) ?: return@setOnShowListener
            button.setOnClickListener {
                all = !all
                val listView = alert.listView
                for (i in checked.indices) {
                    checked[i] = all
                    listView?.setItemChecked(i, all)
                }
                (listView?.adapter as? android.widget.BaseAdapter)?.notifyDataSetChanged()
                button.text = if (all) "清空" else "全选"
            }
        }
    }

    private fun startCacheChapters(book: Book, chapters: List<BookChapter>) {
        if (VoiceTaskService.isRunning) {
            showRunningVoiceTaskDialog()
            return
        }
        VoiceTaskService.startCache(this, book, chapters)
        toastOnUi("已在后台开始缓存，可在通知栏查看进度或取消")
    }

    private fun showRunningVoiceTaskDialog() {
        val msg = VoiceTaskService.statusText.ifBlank { "后台正在处理语音任务" }
        AlertDialog.Builder(this)
            .setTitle("语音任务进行中")
            .setMessage(msg)
            .setPositiveButton("继续后台运行", null)
            .setNegativeButton("取消任务") { _, _ ->
                VoiceTaskService.stop(this)
            }
            .show()
    }

    /** 可取消的后台语音任务：进度对话框持续显示当前阶段，取消后已完成章节保留 */
    private fun runVoiceTask(
        title: String,
        failTitle: String,
        block: suspend (onProgress: (String) -> Unit) -> String
    ) {
        if (voiceTaskRunning) {
            toastOnUi("正在处理语音")
            return
        }
        voiceTaskRunning = true
        val dialog = AlertDialog.Builder(this)
            .setTitle(title)
            .setMessage("准备中…")
            .setNegativeButton("取消") { _, _ -> voiceTaskJob?.cancel() }
            .setOnCancelListener { voiceTaskJob?.cancel() }
            .create()
        dialog.show()
        voiceTaskDialog = dialog
        voiceTaskJob = lifecycleScope.launch {
            try {
                val result = withContext(Dispatchers.IO) {
                    block { msg -> runOnUiThread { if (dialog.isShowing) dialog.setMessage(msg) } }
                }
                dialog.dismiss()
                toastOnUi(result)
                postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
            } catch (e: CancellationException) {
                dialog.dismiss()
                toastOnUi("已取消")
            } catch (e: Exception) {
                dialog.dismiss()
                showError(failTitle, e.localizedMessage.orEmpty())
            } finally {
                voiceTaskRunning = false
                voiceTaskDialog = null
                voiceTaskJob = null
            }
        }
    }

    private fun chooseClearCacheChapters() {
        val book = viewModel.bookData.value ?: return
        if (voiceTaskRunning) {
            toastOnUi("正在处理语音")
            return
        }
        val bookKey = VoiceManager.bookKey(book)
        lifecycleScope.launch {
            val cached = withContext(Dispatchers.IO) {
                val titles = appDb.bookChapterDao.getChapterList(book.bookUrl)
                    .filter { !it.isVolume }
                    .associate { it.index to it.title }
                VoiceManager.listChapterCaches(bookKey).map { (index, size) ->
                    ChapterCacheItem(
                        index = index,
                        title = titles[index] ?: "第${index + 1}章",
                        size = size
                    )
                }
            }
            if (cached.isEmpty()) {
                toastOnUi("本书没有语音缓存")
                return@launch
            }
            val titles = cached.map {
                "${it.index + 1}. ${it.title}  ·  ${VoiceManager.formatCacheSize(it.size)}"
            }.toTypedArray()
            val checked = BooleanArray(cached.size) { cached[it].index == book.durChapterIndex }
            val alert = AlertDialog.Builder(this@TocActivity)
                .setTitle("选择要清除缓存的章节")
                .setMultiChoiceItems(titles, checked) { _, which, isChecked ->
                    checked[which] = isChecked
                }
                .setPositiveButton("清除") { _, _ ->
                    val picked = cached.filterIndexed { i, _ -> checked[i] }
                    if (picked.isEmpty()) {
                        toastOnUi("未选择章节")
                    } else {
                        lifecycleScope.launch {
                            withContext(Dispatchers.IO) {
                                picked.forEach { VoiceManager.clearChapterCache(bookKey, it.index) }
                            }
                            toastOnUi("已清除 ${picked.size} 章缓存")
                            postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
                        }
                    }
                }
                .setNeutralButton("全选", null)
                .setNegativeButton("取消", null)
                .create()
            attachSelectAll(alert, checked)
            alert.show()
        }
    }

    private fun confirmDeleteChapters() {
        val book = viewModel.bookData.value ?: return
        val selected = viewModel.selectedIndexes.toSet()
        if (selected.isEmpty()) {
            toastOnUi("请选择章节")
            return
        }
        AlertDialog.Builder(this)
            .setTitle("删除章节")
            .setMessage("将删除所选 ${selected.size} 章并重新编号，语音缓存同步迁移，操作不可撤销。")
            .setPositiveButton("删除") { _, _ -> deleteChapters(book, selected) }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun deleteChapters(book: Book, selected: Set<Int>) {
        if (BaseReadAloudService.isRun) ReadAloud.stop(this)
        waitDialog.show()
        viewModel.deleteChapters(
            book,
            selected,
            onSuccess = { result ->
                viewModel.setEditMode(false)
                viewModel.bookData.postValue(book)
                viewModel.chapterListCallBack?.upChapterList(null)
                postEvent(EventBus.VOICE_CONFIG_CHANGED, true)
                val readBook = ReadBook.book
                if (readBook != null && readBook.bookUrl == book.bookUrl) {
                    readBook.totalChapterNum = book.totalChapterNum
                    readBook.durChapterIndex = result.durChapterIndex
                    readBook.durChapterTitle = book.durChapterTitle
                    ReadBook.chapterSize = result.remaining
                    ReadBook.durChapterIndex = result.durChapterIndex
                    ReadBook.durChapterPos = result.durChapterPos
                    ReadBook.clearTextChapter()
                    setResult(RESULT_OK, Intent().apply {
                        putExtra("index", result.durChapterIndex)
                        putExtra("chapterPos", result.durChapterPos)
                        putExtra("chapterChanged", true)
                    })
                }
                toastOnUi("已删除 ${result.removed} 章")
            },
            onError = { message -> showError("删除失败", message) }
        ) {
            waitDialog.dismiss()
        }
    }

    private fun showError(title: String, message: String) {
        if (isFinishing || isDestroyed) return
        AlertDialog.Builder(this)
            .setTitle(title)
            .setMessage(message.ifBlank { "未知错误" })
            .setPositiveButton("确定", null)
            .show()
    }

    private data class ChapterCacheItem(val index: Int, val title: String, val size: Long)

    private fun exportChapters(book: Book, chapters: List<BookChapter>) {
        if (!VoiceConfig.bookCacheEnabled(VoiceManager.bookKey(book))) {
            toastOnUi("请先开启本书语音缓存")
            return
        }
        if (VoiceTaskService.isRunning) {
            showRunningVoiceTaskDialog()
            return
        }
        VoiceTaskService.startExport(this, book, chapters)
        toastOnUi("已在后台开始导出，可在通知栏查看进度或取消")
    }

    override fun onTocRegexDialogResult(tocRegex: String) {
        viewModel.bookData.value?.let { book ->
            book.tocUrl = tocRegex
            upBookAndToc(book)
        }
    }

    private fun upBookAndToc(book: Book) {
        viewModel.setEditMode(false)
        waitDialog.show()
        viewModel.upBookTocRule(book) {
            waitDialog.dismiss()
            ReadBook.book?.let { readBook ->
                if (readBook == book) {
                    ReadBook.book = book
                    ReadBook.chapterSize = book.totalChapterNum
                    ReadBook.upMsg(null)
                    ReadBook.loadContent(resetPageOffset = true)
                }
            }
        }
    }

    @Suppress("DEPRECATION")
    private inner class TabFragmentPageAdapter :
        FragmentPagerAdapter(supportFragmentManager, BEHAVIOR_RESUME_ONLY_CURRENT_FRAGMENT) {

        override fun getItem(position: Int): Fragment {
            return when (position) {
                1 -> BookmarkFragment()
                else -> ChapterListFragment()
            }
        }

        override fun getCount(): Int {
            return 2
        }

        override fun getPageTitle(position: Int): CharSequence {
            return when (position) {
                1 -> getString(R.string.bookmark)
                else -> getString(R.string.chapter_list)
            }
        }

    }

}