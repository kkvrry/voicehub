package io.legado.app.help

import io.legado.app.constant.AppConst
import io.legado.app.data.appDb
import io.legado.app.data.entities.DictRule
import io.legado.app.data.entities.HttpTTS
import io.legado.app.data.entities.KeyboardAssist
import io.legado.app.data.entities.ReplaceRule
import io.legado.app.data.entities.RssSource
import io.legado.app.data.entities.TxtTocRule
import io.legado.app.help.config.LocalConfig
import io.legado.app.help.config.ReadBookConfig
import io.legado.app.help.config.ThemeConfig
import io.legado.app.help.coroutine.Coroutine
import io.legado.app.model.BookCover
import io.legado.app.utils.GSON
import io.legado.app.utils.externalFiles
import io.legado.app.utils.fromJsonArray
import io.legado.app.utils.fromJsonObject
import io.legado.app.utils.printOnDebug
import splitties.init.appCtx
import java.io.File

object DefaultData {

    fun upVersion() {
        upReplaceRules()
        upBuiltinPresets()
        upBuiltinFonts()
        if (LocalConfig.versionCode < AppConst.appInfo.versionCode) {
            Coroutine.async {
                if (LocalConfig.needUpHttpTTS) {
                    importDefaultHttpTTS()
                }
                if (LocalConfig.needUpTxtTocRule) {
                    importDefaultTocRules()
                }
                if (LocalConfig.needUpRssSources) {
                    importDefaultRssSources()
                }
                if (LocalConfig.needUpDictRule) {
                    importDefaultDictRules()
                }
            }.onError {
                it.printOnDebug()
            }
        }
    }

    val replaceRules: List<ReplaceRule> by lazy {
        val json = String(
            appCtx.assets.open("defaultData${File.separator}replaceRules.json")
                .readBytes()
        )
        GSON.fromJsonArray<ReplaceRule>(json).getOrThrow()
    }

    /**
     * 内置听书净化规则只导入一次，固定负 id 便于与用户规则区分；
     * 版本升级判定独立于应用 versionCode，避免仅替换资源版本时跳过。
     */
    fun upReplaceRules() {
        if (LocalConfig.needUpReplaceRule) {
            Coroutine.async {
                importDefaultReplaceRules()
            }.onError {
                it.printOnDebug()
            }
        }
    }

    fun importDefaultReplaceRules() {
        appDb.replaceRuleDao.insert(*replaceRules.toTypedArray())
    }

    /**
     * 升级时把新增/调整过的内置阅读样式与主题补齐到用户配置中，不动用户自建项。
     */
    fun upBuiltinPresets() {
        if (LocalConfig.needUpBuiltinPresets) {
            try {
                ReadBookConfig.mergeDefaultPresets()
                ThemeConfig.mergeDefaultThemes()
            } catch (e: Exception) {
                e.printOnDebug()
            }
        }
    }

    private const val bundledFontVersion = 2
    private val fontLock = Any()

    // 内置字体资产名 -> 字体选择列表展示名
    private val bundledFonts = listOf(
        "LXGWWenKaiLite-Regular.ttf" to "霞鹜文楷 Lite.ttf",
        "LXGWNeoXiHei.ttf" to "霞鹜新晰黑.ttf",
        "SourceHanSerifCN-Regular.otf" to "思源宋体 CN.otf"
    )

    /**
     * 把内置字体释放到 externalFiles/font，供字体选择器直接选用；版本标记写在全部复制成功后。
     */
    fun upBuiltinFonts() {
        if (LocalConfig.bundledFontVersion >= bundledFontVersion) return
        Coroutine.async {
            val allOk = bundledFonts.all { (_, displayName) ->
                resolveBundledFont(displayName) != null
            }
            if (allOk) {
                LocalConfig.bundledFontVersion = bundledFontVersion
            }
        }.onError {
            it.printOnDebug()
        }
    }

    /**
     * 解析内置字体：接受展示名（含或不含扩展名）或资产名，缺失时就地从 assets 补拷。
     * 供阅读排版与字体选择器共用，避免异步释放尚未完成时回退系统字体。
     */
    fun resolveBundledFont(fontPath: String): File? {
        if (fontPath.isEmpty()) return null
        val direct = File(fontPath)
        if (direct.isAbsolute) {
            return direct.takeIf { it.exists() && it.length() > 0 }
        }
        val name = fontPath.substringAfterLast('/').substringAfterLast('\\')
        val entry = bundledFonts.firstOrNull { (assetName, displayName) ->
            displayName == name || assetName == name ||
                displayName.substringBeforeLast('.') == name.substringBeforeLast('.')
        } ?: return null
        val fontDir = File(appCtx.externalFiles, "font")
        val target = File(fontDir, entry.second)
        if (target.exists() && target.length() > 0) return target
        return synchronized(fontLock) {
            if (target.exists() && target.length() > 0) return@synchronized target
            kotlin.runCatching {
                if (!fontDir.exists()) {
                    fontDir.mkdirs()
                }
                val tmp = File(fontDir, "${entry.second}.part")
                appCtx.assets.open("font/${entry.first}").use { input ->
                    tmp.outputStream().use { input.copyTo(it) }
                }
                if (!tmp.renameTo(target)) {
                    tmp.copyTo(target, overwrite = true)
                    tmp.delete()
                }
                target.takeIf { it.exists() && it.length() > 0 }
            }.onFailure {
                it.printOnDebug()
            }.getOrNull()
        }
    }

    val httpTTS: List<HttpTTS> by lazy {
        val json =
            String(
                appCtx.assets.open("defaultData${File.separator}httpTTS.json")
                    .readBytes()
            )
        HttpTTS.fromJsonArray(json).getOrElse {
            emptyList()
        }
    }

    val readConfigs: List<ReadBookConfig.Config> by lazy {
        val json = String(
            appCtx.assets.open("defaultData${File.separator}${ReadBookConfig.configFileName}")
                .readBytes()
        )
        GSON.fromJsonArray<ReadBookConfig.Config>(json).getOrNull()
            ?: emptyList()
    }

    val txtTocRules: List<TxtTocRule> by lazy {
        val json = String(
            appCtx.assets.open("defaultData${File.separator}txtTocRule.json")
                .readBytes()
        )
        GSON.fromJsonArray<TxtTocRule>(json).getOrNull() ?: emptyList()
    }

    val themeConfigs: List<ThemeConfig.Config> by lazy {
        val json = String(
            appCtx.assets.open("defaultData${File.separator}${ThemeConfig.configFileName}")
                .readBytes()
        )
        GSON.fromJsonArray<ThemeConfig.Config>(json).getOrNull() ?: emptyList()
    }

    val rssSources: List<RssSource> by lazy {
        val json = String(
            appCtx.assets.open("defaultData${File.separator}rssSources.json")
                .readBytes()
        )
        GSON.fromJsonArray<RssSource>(json).getOrDefault(emptyList())
    }

    val coverRule: BookCover.CoverRule by lazy {
        val json = String(
            appCtx.assets.open("defaultData${File.separator}coverRule.json")
                .readBytes()
        )
        GSON.fromJsonObject<BookCover.CoverRule>(json).getOrThrow()
    }

    val dictRules: List<DictRule> by lazy {
        val json = String(
            appCtx.assets.open("defaultData${File.separator}dictRules.json")
                .readBytes()
        )
        GSON.fromJsonArray<DictRule>(json).getOrThrow()
    }

    val keyboardAssists: List<KeyboardAssist> by lazy {
        val json = String(
            appCtx.assets.open("defaultData${File.separator}keyboardAssists.json")
                .readBytes()
        )
        GSON.fromJsonArray<KeyboardAssist>(json).getOrThrow()
    }

    fun importDefaultHttpTTS() {
        appDb.httpTTSDao.deleteDefault()
        appDb.httpTTSDao.insert(*httpTTS.toTypedArray())
    }

    fun importDefaultTocRules() {
        appDb.txtTocRuleDao.deleteDefault()
        appDb.txtTocRuleDao.insert(*txtTocRules.toTypedArray())
    }

    fun importDefaultRssSources() {
        appDb.rssSourceDao.deleteDefault()
        appDb.rssSourceDao.insert(*rssSources.toTypedArray())
    }

    fun importDefaultDictRules() {
        appDb.dictRuleDao.insert(*dictRules.toTypedArray())
    }

}