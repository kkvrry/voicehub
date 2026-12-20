"""用例层：扫描合并、编辑先写 sidecar、主样例、平台音色、对接口。"""

import json
import time
from pathlib import Path

import pytest

from app.infra.sidecar import SIDECAR_NAME
from app.usecase.library import LibraryError


@pytest.fixture()
def scanned(service, demo_library: Path):
    summary = service.save_folders([str(demo_library)])
    return service, summary


class TestScan:
    def test_voice_folders_and_flat_files_are_all_found(self, scanned):
        service, summary = scanned
        assert summary["voices"] == 4  # 胡桃、钟离、阿米娅、散件
        names = {v.name for v in service.list_voices()}
        assert names == {"胡桃", "钟离", "阿米娅", "散件"}

    def test_category_is_the_parent_folder(self, scanned):
        service, _ = scanned
        hutao = next(v for v in service.list_voices() if v.name == "胡桃")
        assert hutao.category == "原神"
        loose = next(v for v in service.list_voices() if v.name == "散件")
        assert loose.category == ""

    def test_same_named_voices_in_two_roots_are_two_entries(self, service, tmp_path: Path):
        from conftest import make_wav

        for root_name in ("lib_a", "lib_b"):
            make_wav(tmp_path / root_name / "原神" / "胡桃" / "默认.wav")
        service.save_folders([str(tmp_path / "lib_a"), str(tmp_path / "lib_b")])
        hutao = [v for v in service.list_voices() if v.name == "胡桃"]
        assert len(hutao) == 2
        assert hutao[0].id != hutao[1].id

    def test_sidecar_txt_and_list_feed_sample_text(self, scanned):
        service, _ = scanned
        hutao = next(v for v in service.list_voices() if v.name == "胡桃")
        full = service.get_voice(hutao.id)
        text_of = {s.file: s.text for s in full.samples}
        assert text_of["开心.wav"] == "吃饱喝饱，一路走好！"  # 同名 txt
        zhongli = next(v for v in service.list_voices() if v.name == "钟离")
        zfull = service.get_voice(zhongli.id)
        assert zfull.samples[0].text == "欲买桂花同载酒"  # list 清单

    def test_main_sample_prefers_the_default_mark(self, scanned):
        service, _ = scanned
        hutao = next(v for v in service.list_voices() if v.name == "胡桃")
        assert hutao.main_sample == "默认.wav"

    def test_duration_is_probed_for_wav(self, scanned):
        service, _ = scanned
        hutao = next(v for v in service.list_voices() if v.name == "胡桃")
        full = service.get_voice(hutao.id)
        durations = {s.file: s.duration for s in full.samples}
        assert durations["开心.wav"] == pytest.approx(0.4, abs=0.05)

    def test_scanning_never_writes_into_the_library(self, scanned, demo_library: Path):
        sidecars = list(demo_library.rglob(SIDECAR_NAME))
        assert sidecars == []

    def test_a_second_scan_is_refused_while_one_is_running(self, scanned):
        """两次并行扫描会互相把对方刚写的行当成"已消失"——第二次直接 409。"""
        service, _ = scanned
        service._scan_lock.acquire()
        try:
            with pytest.raises(LibraryError) as caught:
                service.scan()
        finally:
            service._scan_lock.release()
        assert caught.value.status == 409
        assert caught.value.code == "scan_in_progress"


class TestEdit:
    def _hutao(self, service):
        return next(v for v in service.list_voices() if v.name == "胡桃")

    def test_update_writes_the_sidecar_first(self, scanned, demo_library: Path):
        service, _ = scanned
        hutao = self._hutao(service)
        service.update_voice(hutao.id, {"gender": "female", "tags": ["活泼", "火系"]})
        raw = json.loads(
            (demo_library / "原神" / "胡桃" / SIDECAR_NAME).read_text(encoding="utf-8")
        )
        assert raw["gender"] == "female" and raw["tags"] == ["活泼", "火系"]
        again = self._hutao(service)
        assert again.gender == "female"

    def test_rescan_keeps_sidecar_values(self, scanned):
        service, _ = scanned
        hutao = self._hutao(service)
        service.update_voice(hutao.id, {"gender": "female", "description": "适合元气少女"})
        service.scan()
        again = self._hutao(service)
        assert again.gender == "female" and again.description == "适合元气少女"

    def test_sample_tags_land_in_the_sidecar(self, scanned, demo_library: Path):
        service, _ = scanned
        hutao = self._hutao(service)
        service.update_sample(hutao.id, "难过.wav", {"tags": ["哭腔", "低声"]})
        raw = json.loads(
            (demo_library / "原神" / "胡桃" / SIDECAR_NAME).read_text(encoding="utf-8")
        )
        assert raw["samples"]["难过.wav"]["tags"] == ["哭腔", "低声"]

    def test_sample_tags_survive_a_rescan(self, scanned):
        """标签要跟着**这一段音频**走：重扫一次还在（它是 sidecar 里的一行，不是内存里的）。"""
        service, _ = scanned
        hutao = self._hutao(service)
        service.update_sample(hutao.id, "难过.wav", {"tags": ["哭腔"]})
        service.scan()
        full = service.get_voice(hutao.id)
        tags_of = {s.file: s.tags for s in full.samples}
        assert tags_of["难过.wav"] == ("哭腔",)
        # 别的样例没被顺手写上——一次只改一条。
        assert tags_of["开心.wav"] == ()

    def test_sample_text_edit_lands_in_the_sidecar(self, scanned, demo_library: Path):
        service, _ = scanned
        hutao = self._hutao(service)
        service.update_sample(hutao.id, "难过.wav", {"text": "呜……", "emotion": "难过"})
        raw = json.loads(
            (demo_library / "原神" / "胡桃" / SIDECAR_NAME).read_text(encoding="utf-8")
        )
        entry = raw["samples"]["难过.wav"]
        assert entry["text"] == "呜……"
        assert entry["emotion"] == "难过"
        # 时长备份搭这一条一起写（它是重扫时的兜底，见 tests/test_scan_incremental.py）。
        assert entry["duration"] > 0
        # 字节数是那份备份的校验值：改文本不能把它丢了，否则这个文件下次要被重量。
        assert entry["bytes"] > 0

    def test_sidecar_beats_txt_after_an_edit(self, scanned):
        service, _ = scanned
        hutao = self._hutao(service)
        service.update_sample(hutao.id, "开心.wav", {"text": "改过的台词"})
        service.scan()
        full = service.get_voice(hutao.id)
        text_of = {s.file: s.text for s in full.samples}
        assert text_of["开心.wav"] == "改过的台词"

    def test_main_sample_round_trip(self, scanned):
        service, _ = scanned
        hutao = self._hutao(service)
        service.set_main_sample(hutao.id, "开心.wav")
        assert self._hutao(service).main_sample == "开心.wav"
        service.set_main_sample(hutao.id, "")
        assert self._hutao(service).main_sample == "默认.wav"

    def test_prefs_go_into_the_sidecar_too(self, scanned, demo_library: Path):
        """偏好写库**也写目录里的 sidecar**：搬家后 id 变了，靠它才找得回来。"""
        service, _ = scanned
        hutao = self._hutao(service)
        service.set_prefs(hutao.id, favorite=True, hidden=True)
        raw = json.loads(
            (demo_library / "原神" / "胡桃" / SIDECAR_NAME).read_text(encoding="utf-8")
        )
        assert raw["favorite"] is True and raw["hidden"] is True
        again = self._hutao(service)
        assert again.favorite and again.hidden

    def test_prefs_survive_a_rescan(self, scanned):
        service, _ = scanned
        hutao = self._hutao(service)
        service.set_prefs(hutao.id, favorite=True)
        service.scan()
        assert self._hutao(service).favorite


class TestRemoveSample:
    """移除一段样例：文件走回收站，清单与 sidecar 同时少一条。

    回收站是**系统的**：用例里换成"直接删掉那个文件"，验的是"文件真的离开了原位"
    （换成人手点会进回收站，可还原），不在测试机上往回收站塞东西。
    """

    def _hutao(self, service):
        return next(v for v in service.list_voices() if v.name == "胡桃")

    def test_file_leaves_disk_and_the_sidecar_row_goes_with_it(
        self, scanned, demo_library: Path, monkeypatch: pytest.MonkeyPatch
    ):
        import app.usecase.library as library_module

        service, _ = scanned
        hutao = self._hutao(service)
        # 两条都先改过：这样 sidecar 里两条都在，删掉一条之后能验"别的那条没被顺手抹掉"。
        service.update_sample(hutao.id, "难过.wav", {"text": "呜……", "tags": ["哭腔"]})
        service.update_sample(hutao.id, "开心.wav", {"text": "吃饱喝饱，一路走好！"})
        target = demo_library / "原神" / "胡桃" / "难过.wav"
        trashed: list[str] = []

        def fake_trash(path: Path) -> None:
            trashed.append(str(path))
            Path(path).unlink()

        monkeypatch.setattr(library_module, "move_to_trash", fake_trash)

        full = service.delete_sample(hutao.id, "难过.wav")

        assert trashed == [str(target)], "文件要走那条可还原的路，不是只改库里那行"
        assert not target.exists()
        assert "难过.wav" not in {s.file for s in full.samples}
        raw = json.loads((target.parent / SIDECAR_NAME).read_text(encoding="utf-8"))
        assert "难过.wav" not in raw.get("samples", {})
        assert raw["samples"]["开心.wav"]["text"] == "吃饱喝饱，一路走好！", "别的那条不该被顺手抹掉"
        # 重扫不会把它认回来（只摘记录那一路会）。
        service.scan()
        assert "难过.wav" not in {s.file for s in service.get_voice(hutao.id).samples}

    def test_removing_the_main_sample_moves_the_mark(
        self, scanned, demo_library: Path, monkeypatch: pytest.MonkeyPatch
    ):
        import app.usecase.library as library_module

        service, _ = scanned
        hutao = self._hutao(service)
        service.set_main_sample(hutao.id, "开心.wav")
        monkeypatch.setattr(library_module, "move_to_trash", lambda path: Path(path).unlink())

        service.delete_sample(hutao.id, "开心.wav")

        again = self._hutao(service)
        # 用户指定那条没了 → 按"默认标记 → 升序第一条"重新落一条，
        # sidecar 里也不许留一个指向空文件的名字。
        assert again.main_sample == "默认.wav"
        raw = json.loads(
            (demo_library / "原神" / "胡桃" / SIDECAR_NAME).read_text(encoding="utf-8")
        )
        assert raw["main_sample"] == "默认.wav"

    def test_unknown_sample_is_a_readable_404(self, scanned):
        from app.usecase.library import LibraryError

        service, _ = scanned
        hutao = self._hutao(service)
        with pytest.raises(LibraryError) as err:
            service.delete_sample(hutao.id, "没有这段.wav")
        assert err.value.code == "sample_not_found"
        assert err.value.status == 404

    def test_trash_error_but_the_file_is_gone_still_finishes(
        self, scanned, monkeypatch: pytest.MonkeyPatch
    ):
        """**文件真的走了、回收站却回一个错误码**时照样收尾。

        沙箱里实测过这种：``SHFileOperationW`` 回 2（找不到文件），而文件确实已经
        进了回收站。这时若照错误码退出，库里就留下"有记录、没文件"的残样——
        点开详情是一条播不了的音频。
        """
        import app.usecase.library as library_module
        from app.infra.trash import TrashError

        service, _ = scanned
        hutao = self._hutao(service)

        def fake_trash(path: Path) -> None:
            Path(path).unlink()
            raise TrashError("移入回收站失败（系统返回 2），文件未变更，库中记录保留。")

        monkeypatch.setattr(library_module, "move_to_trash", fake_trash)

        full = service.delete_sample(hutao.id, "难过.wav")
        assert "难过.wav" not in {s.file for s in full.samples}

    def test_trash_error_with_the_file_still_there_keeps_the_record(
        self, scanned, monkeypatch: pytest.MonkeyPatch
    ):
        """文件还在 = 什么都没动，记录也不该变——这条是上面那条的对照组。"""
        import app.usecase.library as library_module
        from app.infra.trash import TrashError
        from app.usecase.library import LibraryError

        service, _ = scanned
        hutao = self._hutao(service)
        monkeypatch.setattr(
            library_module, "move_to_trash", lambda path: (_ for _ in ()).throw(TrashError("磁盘忙"))
        )

        with pytest.raises(LibraryError) as err:
            service.delete_sample(hutao.id, "难过.wav")
        assert "磁盘忙" in str(err.value)
        assert "难过.wav" in {s.file for s in service.get_voice(hutao.id).samples}


class TestPlatformVoices:
    def test_register_and_update(self, service):
        from app.engines.base import VoiceMeta

        voice = service.add_platform_voice(
            "minimax", VoiceMeta(id="MX_001", name="林晚", category="女声", tags=("温柔",))
        )
        assert voice.id == "minimax:MX_001"
        assert service.get_voice("minimax:MX_001").shown_name == "林晚"
        service.update_voice("minimax:MX_001", {"gender": "female"})
        assert service.get_voice("minimax:MX_001").gender == "female"

    def test_import_writes_the_whole_page_and_keeps_user_edits(self, service):
        """整页清单一次入库：条数对得上，用户填过的推断字段不被平台的推断盖回去。"""
        from app.engines.base import VoiceMeta

        page = tuple(VoiceMeta(id=f"V{i}", name=f"音色{i}", category="旁白") for i in range(50))
        assert service.import_platform_voices("minimax", page) == (50, 0)
        assert len(service.list_voices(source="minimax")) == 50

        service.update_voice("minimax:V3", {"gender": "female"})
        assert service.import_platform_voices("minimax", page) == (0, 50)
        assert service.get_voice("minimax:V3").gender == "female"
        # 只增改、不删：这一批只有 1 条时，其余 49 条仍然在
        assert service.import_platform_voices("minimax", page[:1]) == (0, 1)
        assert len(service.list_voices(source="minimax")) == 50

    def test_local_voices_cannot_be_deleted_through_the_api(self, scanned):
        service, _ = scanned
        hutao = next(v for v in service.list_voices() if v.name == "胡桃")
        with pytest.raises(Exception, match="本地音色"):
            service.delete_platform_voice(hutao.id)

    def test_clearing_a_source_removes_only_its_entries(self, service):
        from app.engines.base import VoiceMeta

        service.add_platform_voice("fish_audio", VoiceMeta(id="f1", name="甲"))
        service.add_platform_voice("fish_audio", VoiceMeta(id="f2", name="乙"))
        service.add_platform_voice("minimax", VoiceMeta(id="m1", name="丙"))

        assert service.clear_source_voices("fish_audio") == 2
        assert service.list_voices(source="fish_audio") == []
        assert [v.source for v in service.list_voices()] == ["minimax"]

    def test_local_voices_cannot_be_cleared_by_source(self, scanned):
        service, _ = scanned
        with pytest.raises(LibraryError, match="平台来源"):
            service.clear_source_voices("local")


class TestReference:
    def test_reference_gives_path_text_emotion_in_one_call(self, scanned):
        service, _ = scanned
        hutao = next(v for v in service.list_voices() if v.name == "胡桃")
        ref = service.reference_of(hutao.id)
        assert ref["sample_path"].endswith("默认.wav")
        assert ref["voice"] == "胡桃"
        service.set_main_sample(hutao.id, "开心.wav")
        ref = service.reference_of(hutao.id)
        assert ref["sample_path"].endswith("开心.wav")
        assert ref["text"] == "吃饱喝饱，一路走好！"


class TestGeneratedFilesInsideTheLibrary:
    """生成结果目录指进音色库时，引擎产物仍然是平台音色的样例，不是本地音色。"""

    def test_engine_folders_inside_a_scan_root_are_not_scanned_as_local_voices(
        self, service, data_dir: Path, tmp_path: Path
    ) -> None:
        from conftest import make_wav

        from app.engines.registry import list_engines
        from app.infra.config import load_config, save_config

        engine = list_engines()["minimax"]
        root = tmp_path / "library"
        make_wav(root / engine.label / "林晚" / "默认.wav")

        # 把「生成结果目录」指到扫描根：引擎保存目录 = 扫描根/<引擎 label>。
        config = load_config()
        config.output_dir = str(root)
        save_config(config)

        summary = service.save_folders([str(root)])
        assert summary["voices"] == 0
        assert service.list_voices() == []

    def test_a_sibling_folder_is_still_a_local_voice(
        self, service, data_dir: Path, tmp_path: Path
    ) -> None:
        from conftest import make_wav

        from app.engines.registry import list_engines
        from app.infra.config import load_config, save_config

        engine = list_engines()["minimax"]
        root = tmp_path / "library"
        make_wav(root / "原神" / "胡桃" / "默认.wav")
        make_wav(root / engine.label / "林晚" / "默认.wav")

        config = load_config()
        config.output_dir = str(root)
        save_config(config)

        summary = service.save_folders([str(root)])
        assert summary["voices"] == 1
        assert [voice.name for voice in service.list_voices()] == ["胡桃"]

    def test_changing_the_global_output_dir_can_move_what_was_generated(
        self, client, data_dir: Path
    ) -> None:
        old = data_dir / "generated" / "MiniMax" / "林晚"
        old.mkdir(parents=True)
        (old / "x.wav").write_bytes(b"RIFF-cache")
        target = data_dir / "out2"

        preview = client.post("/api/v1/output/preview", json={"dir": str(target)}).json()
        assert preview["needed"] is True
        assert preview["entries"] == 1

        body = client.put(
            "/api/v1/output", json={"dir": str(target), "migrate": True}
        ).json()
        assert body["moved"]["moved"] == 1
        assert (target / "MiniMax" / "林晚" / "x.wav").is_file()
        assert not (old / "x.wav").exists()


@pytest.fixture()
def generated_output(data_dir: Path, tmp_path: Path):
    """把全局生成目录指到 ``tmp``，并在里面放一条 MiniMax 的产物（林晚）。"""
    from conftest import make_wav

    from app.engines.registry import list_engines
    from app.infra.config import load_config, save_config

    engine = list_engines()["minimax"]
    root = tmp_path / "output"
    make_wav(root / engine.label / "林晚" / "默认.wav", seconds=0.3)
    config = load_config()
    config.output_dir = str(root)
    save_config(config)
    return engine, root


@pytest.fixture()
def scan_counter(monkeypatch):
    """数一数真的扫了几次磁盘（命中缓存就不该再扫）。"""
    from app.usecase.library import LibraryService

    scans: list[Path] = []
    original = LibraryService._scan_generated

    def counting(path: Path):
        scans.append(path)
        return original(path)

    monkeypatch.setattr(LibraryService, "_scan_generated", staticmethod(counting))
    return scans


class TestGeneratedIndexCache:
    """产物索引缓存与首页零读盘契约。

    - ``list_voices()`` 纯查 ``hub.db``（零磁盘遍历、零 ``read_sidecar``、零 ``ffprobe``、零 ``load_config``）；
    - ``_generated_index()`` 按「根目录 mtime + TTL」缓存，写盘主动失效、新目录立刻重建。
    """

    def test_list_voices_does_zero_disk_io(
        self, service, demo_library: Path, generated_output, scan_counter, monkeypatch
    ):
        import app.usecase.library as library_module

        service.save_folders([str(demo_library)])
        scan_counter.clear()

        def forbid_sidecar(*_args, **_kwargs):
            raise AssertionError("list_voices() 不允许逐条读 voice.json")

        def forbid_config(*_args, **_kwargs):
            raise AssertionError("list_voices() 不允许循环 load_config()")

        def forbid_probe(*_args, **_kwargs):
            raise AssertionError("list_voices() 不允许起 ffprobe")

        monkeypatch.setattr(library_module, "read_sidecar", forbid_sidecar)
        monkeypatch.setattr(library_module, "load_config", forbid_config)
        monkeypatch.setattr(library_module, "probe_duration_cached", forbid_probe)

        listed = service.list_voices()
        assert len(listed) == 4
        assert scan_counter == []

    def test_generated_index_reuses_cache_and_invalidation_forces_rescan(
        self, service, generated_output, scan_counter
    ):
        engine, _root = generated_output
        service._generated_index(engine.key)
        first = len(scan_counter)
        assert first == 1
        service._generated_index(engine.key)
        service._generated_index(engine.key)
        assert len(scan_counter) == first

        service.invalidate_generated(engine.key)
        service._generated_index(engine.key)
        assert len(scan_counter) == first + 1

    def test_a_new_output_folder_is_visible_on_the_next_index(self, service, generated_output):
        """新目录会改根 mtime——不必等 TTL 过期，下一次索引就该看到。"""
        from conftest import make_wav

        engine, root = generated_output
        assert "林晚" in service._generated_index(engine.key).by_name
        # Windows 的目录 mtime 分辨率可能比连续两次创建更粗；给文件系统一个刻度。
        time.sleep(0.02)
        make_wav(root / engine.label / "顾青" / "默认.wav", seconds=0.3)
        assert "顾青" in service._generated_index(engine.key).by_name

    def test_generated_index_coalesces_concurrent_scans(
        self, service, generated_output, monkeypatch
    ):
        """冷缓存并发读取同一引擎时只扫描一次磁盘，不发生缓存击穿。"""
        import threading

        from app.usecase.library import LibraryService

        engine, _root = generated_output
        original = LibraryService._scan_generated
        entered = threading.Event()
        release = threading.Event()
        calls: list[Path] = []

        def slow_scan(path: Path):
            calls.append(path)
            entered.set()
            release.wait(timeout=5)
            return original(path)

        monkeypatch.setattr(LibraryService, "_scan_generated", staticmethod(slow_scan))

        results: list[object] = []
        errors: list[Exception] = []

        def worker() -> None:
            try:
                results.append(service._generated_index(engine.key))
            except Exception as exc:  # noqa: BLE001 - 仅测试线程失败诊断
                errors.append(exc)

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        assert entered.wait(timeout=5)
        t2.start()
        # 给第二个线程一点时间进入按引擎扫描锁等待，再放行第一次扫描。
        time.sleep(0.05)
        release.set()
        t1.join(timeout=5)
        t2.join(timeout=5)

        assert not errors
        assert len(calls) == 1
        assert len(results) == 2
        assert results[0] is results[1]

    def test_in_flight_scan_does_not_overwrite_invalidation(
        self, service, generated_output, monkeypatch
    ):
        """扫描进行中收到 invalidate_generated() 时，旧扫描结果不得回写缓存。"""
        import threading

        from conftest import make_wav

        from app.usecase.library import LibraryService

        engine, root = generated_output
        original = LibraryService._scan_generated
        entered = threading.Event()
        release = threading.Event()
        scan_count = 0

        def controlled_scan(path: Path):
            nonlocal scan_count
            scan_count += 1
            snapshot = original(path)
            if scan_count == 1:
                entered.set()
                release.wait(timeout=5)
            return snapshot

        monkeypatch.setattr(LibraryService, "_scan_generated", staticmethod(controlled_scan))

        stale_out: list[object] = []

        def slow_reader() -> None:
            stale_out.append(service._generated_index(engine.key))

        t = threading.Thread(target=slow_reader)
        t.start()
        assert entered.wait(timeout=5)

        # 往已有目录写新文件（不改根目录 mtime，仅靠 invalidate_generated 触发失效），
        # 并验证 invalidate_generated 在扫描进行中不会死锁或阻塞。
        make_wav(root / engine.label / "林晚" / "新增.wav", seconds=0.2)
        service.invalidate_generated(engine.key)
        release.set()
        t.join(timeout=5)

        assert scan_count == 1
        assert len(stale_out) == 1
        # 下一次读取必须重扫并看到新文件，而不能命中旧扫描回写的缓存。
        fresh = service._generated_index(engine.key)
        assert scan_count == 2
        assert any(p.name == "新增.wav" for p in fresh.by_name["林晚"])


class TestPlatformSamplesInsideTheLibrary:
    """平台音色的样例就躺在扫描根里（生成时落进那个文件夹）。

    那 16 个文件夹的名字是平台音色 id（``Chinese (Mandarin)_Gentle_Senior``），
    而平台音色自己有显示名（``温柔学姐``）。所以文件夹不再单独列：按平台音色出现，
    样例、主样例、封面都还是同一个文件夹里的东西——「生成样例」也写回那里。
    """

    @pytest.fixture()
    def linked(self, service, tmp_path: Path):
        from conftest import make_wav

        from app.engines.base import VoiceMeta
        from app.infra.sidecar import Sidecar, write_sidecar

        root = tmp_path / "library"
        folder = root / "MiniMax" / "Chinese (Mandarin)_Gentle_Senior"
        make_wav(folder / "20261031-201440-01.wav", seconds=0.3)
        write_sidecar(
            folder,
            Sidecar(
                origin={
                    "voice_id": "minimax:Chinese (Mandarin)_Gentle_Senior",
                    "engine": "minimax",
                },
                samples={"20261031-201440-01.wav": {"text": "你说的对"}},
            ),
        )
        voice = service.add_platform_voice(
            "minimax", VoiceMeta(id="Chinese (Mandarin)_Gentle_Senior", name="温柔学姐")
        )
        service.save_folders([str(root)])
        return service, root, folder, voice

    def test_the_folder_is_not_a_local_voice_of_its_own(self, linked):
        service, *_ = linked
        listed = service.list_voices()
        assert [voice.id for voice in listed] == ["minimax:Chinese (Mandarin)_Gentle_Senior"]
        # 卡片上写平台给的显示名，不是文件夹名（= 音色 id）。
        assert listed[0].shown_name == "温柔学姐"

    def test_the_platform_voice_owns_the_samples_in_that_folder(self, linked):
        service, _root, folder, voice = linked
        full = service.get_voice(voice.id)
        assert full.folder == str(folder)
        assert [sample.file for sample in full.samples] == ["20261031-201440-01.wav"]
        assert full.samples[0].text == "你说的对"
        assert full.main_sample == "20261031-201440-01.wav"

    def test_the_scan_root_stops_counting_it(self, linked):
        service, *_ = linked
        tree = service.tree()
        assert tree["roots"][0]["total"] == 0
        assert tree["total"] == 1  # 只剩那条平台音色

    def test_removing_the_platform_voice_gives_the_folder_back(self, linked):
        service, _root, _folder, voice = linked
        service.delete_platform_voice(voice.id)
        listed = service.list_voices()
        assert [item.name for item in listed] == ["Chinese (Mandarin)_Gentle_Senior"]
        assert listed[0].sample_count == 1

    def test_new_samples_are_written_back_into_that_folder(self, linked):
        from conftest import make_wav

        from app.infra import archive

        service, _root, folder, voice = linked
        full = service.get_voice(voice.id)
        target = service.sample_folder(full)
        assert target == folder

        fresh = folder / "tmp.wav"
        make_wav(fresh, seconds=0.3)
        archive.write_audio(
            "minimax",
            "MiniMax",
            full.name,
            fresh.read_bytes(),
            fmt="wav",
            voice_id=voice.id,
            text="新的一段",
            folder=target,
        )
        fresh.unlink()
        # 不重扫：样例目录就是事实，下一次读详情就该看到两段。
        again = service.get_voice(voice.id)
        assert len(again.samples) == 2


class TestPlatformSamplesApi:
    """接口那一侧：卡片有 ``main_audio_url``，点开就能播。"""

    def test_the_card_points_at_a_playable_url(self, client, library, tmp_path: Path):
        from conftest import make_wav

        from app.engines.base import VoiceMeta
        from app.infra.sidecar import Sidecar, write_sidecar

        root = tmp_path / "library"
        folder = root / "MiMo" / "Chloe"
        make_wav(folder / "20261017-180614-01.wav", seconds=0.3)
        write_sidecar(
            folder,
            Sidecar(origin={"voice_id": "mimo:Chloe", "engine": "mimo"}),
        )
        library.add_platform_voice("mimo", VoiceMeta(id="Chloe", name="Chloe"))
        library.save_folders([str(root)])

        body = client.get("/api/v1/voices", params={"source": "mimo"}).json()
        card = body["data"][0]
        assert card["sample_count"] == 1
        assert card["main_audio_url"]

        audio = client.get(card["main_audio_url"])
        assert audio.status_code == 200
        assert audio.headers["content-type"].startswith("audio/")

        detail = client.get(f"/api/v1/voices/{card['id']}").json()
        assert detail["folder"] == str(folder)
        assert detail["samples"][0]["file"] == "20261017-180614-01.wav"


class TestPlatformSampleUnification:
    """平台音色样例与 hub.db / voice.json 统一架构契约。"""

    def test_sync_voice_samples_persists_into_db_and_survives_refresh(
        self, service, tmp_path: Path
    ) -> None:
        from conftest import make_wav

        from app.engines.base import VoiceMeta
        from app.infra import archive

        voice = service.add_platform_voice(
            "breeze_cloud", VoiceMeta(id="voc_1", name="晓岚", category="旁白叙事")
        )
        raw_wav = tmp_path / "src.wav"
        make_wav(raw_wav, seconds=0.5)
        _rel, written = archive.write_audio(
            "breeze_cloud",
            "BreezeTTS Cloud",
            "voc_1",
            raw_wav.read_bytes(),
            fmt="wav",
            voice_id=voice.id,
            text="你好世界",
            groups=("旁白叙事",),
        )
        synced = service.sync_voice_samples(voice.id, written.parent)
        assert synced is not None
        assert synced.folder == str(written.parent)
        assert synced.main_sample == written.name
        assert synced.sample_count == 1
        assert service.duration_of(written) == pytest.approx(0.5, abs=0.05)

        # 纯查 hub.db（list_voices）即可见 folder / main_sample / sample_count，且不生重复 local 行
        listed = service.list_voices(source="breeze_cloud")
        assert len(listed) == 1
        assert listed[0].folder == str(written.parent)
        assert listed[0].main_sample == written.name
        assert listed[0].sample_count == 1
        assert service.list_voices(source="local") == []

        # 刷新平台元数据（import_platform_voices / add_platform_voice）严禁清空已有 folder/samples
        service.import_platform_voices(
            "breeze_cloud",
            (VoiceMeta(id="voc_1", name="晓岚新版", category="旁白叙事"),),
        )
        after_import = service._db.get_voice(voice.id, with_samples=True)
        assert after_import is not None
        assert after_import.display == "晓岚新版"
        assert after_import.folder == str(written.parent)
        assert after_import.main_sample == written.name
        assert [s.file for s in after_import.samples] == [written.name]

        # update_voice 也不得抹掉 samples
        service.update_voice(voice.id, {"description": "更新描述"})
        after_edit = service._db.get_voice(voice.id, with_samples=True)
        assert after_edit is not None
        assert after_edit.description == "更新描述"
        assert [s.file for s in after_edit.samples] == [written.name]

    def test_platform_sample_mutations_double_write_sidecar_and_db(
        self, service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from conftest import make_wav

        import app.usecase.library as library_module
        from app.engines.base import VoiceMeta
        from app.infra import archive
        from app.infra.sidecar import read_sidecar

        voice = service.add_platform_voice("minimax", VoiceMeta(id="MX_9", name="林晚"))
        wav_a = tmp_path / "a.wav"
        wav_b = tmp_path / "b.wav"
        make_wav(wav_a, seconds=0.4)
        make_wav(wav_b, seconds=0.8)

        _rel, first = archive.write_audio(
            "minimax", "MiniMax", "MX_9", wav_a.read_bytes(), fmt="wav", voice_id=voice.id
        )
        service.sync_voice_samples(voice.id, first.parent)

        # update_sample 双写 voice.json 与 hub.db
        service.update_sample(voice.id, first.name, {"text": "首句台词", "emotion": "开心"})
        db_row = service._db.get_voice(voice.id, with_samples=True)
        assert db_row is not None
        assert db_row.folder == str(first.parent)
        assert db_row.samples[0].text == "首句台词"
        assert read_sidecar(first.parent).samples[first.name]["text"] == "首句台词"

        # add_sample 允许有本地目录的平台音色，双写且不产生重复 local 行
        added = service.add_sample(
            voice.id, wav_b, name=first.name, params={"step": "denoise"}, seconds=0.8
        )
        assert added.file.endswith(".wav")
        assert service.list_voices(source="local") == []
        db_after_add = service._db.get_voice(voice.id, with_samples=True)
        assert db_after_add is not None
        assert len(db_after_add.samples) == 2

        # set_main_sample 双写 voice.json 与 hub.db
        service.set_main_sample(voice.id, added.file)
        assert service._db.get_voice(voice.id, with_samples=False).main_sample == added.file
        assert read_sidecar(first.parent).main_sample == added.file

        # replace_sample_audio 双写 voice.json、hub.db 与 probe_cache
        monkeypatch.setattr(library_module, "move_to_trash", lambda p: Path(p).unlink())
        service.replace_sample_audio(voice.id, first.name, wav_b, params={"trim": "1"}, seconds=0.8)
        db_after_replace = service._db.get_voice(voice.id, with_samples=True)
        assert db_after_replace is not None
        by_file = {s.file: s for s in db_after_replace.samples}
        assert by_file[first.name].duration == pytest.approx(0.8, abs=0.01)
        assert service.duration_of(first) == pytest.approx(0.8, abs=0.01)

        # delete_sample 双写 voice.json 与 hub.db
        service.delete_sample(voice.id, added.file)
        db_after_del = service._db.get_voice(voice.id, with_samples=True)
        assert db_after_del is not None
        assert [s.file for s in db_after_del.samples] == [first.name]
        assert db_after_del.main_sample == first.name

    def test_scan_and_get_voice_self_heal_legacy_platform_samples(
        self, service, tmp_path: Path
    ) -> None:
        from conftest import make_wav

        from app.engines.base import VoiceMeta
        from app.infra import archive

        # 1) 历史遗留平台行无 folder，但引擎保存目录已有音频 → scan() 自动入库
        v1 = service.add_platform_voice("minimax", VoiceMeta(id="OLD_1", name="旧一"))
        wav = tmp_path / "s.wav"
        make_wav(wav, seconds=0.3)
        _rel, p1 = archive.write_audio(
            "minimax", "MiniMax", "OLD_1", wav.read_bytes(), fmt="wav", voice_id=v1.id
        )
        assert service._db.get_voice(v1.id, with_samples=False).folder == ""
        service.scan()
        assert service.list_voices(source="local") == []
        row1 = service._db.get_voice(v1.id, with_samples=True)
        assert row1 is not None and row1.folder == str(p1.parent)
        assert [s.file for s in row1.samples] == [p1.name]

        # 2) 未触发 scan 时，首次 get_voice() 对单条懒自愈入库
        v2 = service.add_platform_voice("minimax", VoiceMeta(id="OLD_2", name="旧二"))
        _rel, p2 = archive.write_audio(
            "minimax", "MiniMax", "OLD_2", wav.read_bytes(), fmt="wav", voice_id=v2.id
        )
        assert service._db.get_voice(v2.id, with_samples=False).folder == ""
        healed = service.get_voice(v2.id)
        assert healed.folder == str(p2.parent)
        assert service._db.get_voice(v2.id, with_samples=False).folder == str(p2.parent)

    def test_duration_read_order_prefers_db_then_sidecar_then_ffprobe(
        self, service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.engines.base import VoiceMeta
        from app.infra import audioprobe
        from app.infra.db import path_key
        from app.infra.sidecar import Sidecar, read_sidecar, write_sidecar

        calls: list[Path] = []
        monkeypatch.setattr(audioprobe, "_resolve_ffprobe", lambda configured: "ffprobe")
        monkeypatch.setattr(
            audioprobe,
            "_ffprobe_duration",
            lambda path, _ffprobe: calls.append(path) or 7.25,
        )

        voice = service.add_platform_voice("minimax", VoiceMeta(id="ORD_1", name="顺序"))
        folder = tmp_path / "ord"
        folder.mkdir()
        audio = folder / "20261213-120000-01.mp3"
        audio.write_bytes(b"mp3-bytes")
        stat = audio.stat()

        # 1) hub.db probe_cache 优先于 voice.json 与 ffprobe
        write_sidecar(
            folder,
            Sidecar(
                origin={"voice_id": voice.id, "engine": "minimax"},
                samples={audio.name: {"duration": 3.5, "bytes": stat.st_size}},
            ),
        )
        service._db.remember_durations([(path_key(str(audio)), stat.st_size, stat.st_mtime, 4.5)])
        synced = service.sync_voice_samples(voice.id, folder)
        assert synced is not None and synced.samples[0].duration == 4.5
        assert calls == []

        # 2) hub.db 未命中时走 voice.json（字节数匹配）并回填 probe_cache，不起 ffprobe
        audio2 = folder / "20261213-120000-02.mp3"
        audio2.write_bytes(b"second-mp3")
        stat2 = audio2.stat()
        write_sidecar(
            folder,
            Sidecar(
                origin={"voice_id": voice.id, "engine": "minimax"},
                samples={
                    audio.name: {"duration": 3.5, "bytes": stat.st_size},
                    audio2.name: {"duration": 5.5, "bytes": stat2.st_size},
                },
            ),
        )
        synced = service.sync_voice_samples(voice.id, folder)
        assert synced is not None
        by_file = {s.file: s.duration for s in synced.samples}
        assert by_file[audio2.name] == 5.5
        assert service.duration_of(audio2) == 5.5
        assert calls == []

        # 3) 两处均未命中时走 ffprobe，并双写回 voice.json 与 hub.db
        audio3 = folder / "20261213-120000-03.mp3"
        audio3.write_bytes(b"third-mp3")
        synced = service.sync_voice_samples(voice.id, folder)
        assert synced is not None
        by_file = {s.file: s.duration for s in synced.samples}
        assert by_file[audio3.name] == 7.25
        assert len(calls) == 1
        assert service.duration_of(audio3) == 7.25
        side_after = read_sidecar(folder)
        assert side_after.samples[audio3.name]["duration"] == 7.25
        assert side_after.samples[audio3.name]["bytes"] == audio3.stat().st_size

    def test_multi_folder_platform_samples_consolidate_with_collision_rename(
        self, service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """多目录平台音色合并搬迁：同名文件顺延改名、sidecar 合并、次目录清理，且不重复写库。"""
        from conftest import make_wav

        from app.engines.base import VoiceMeta
        from app.infra import archive
        from app.infra.sidecar import Sidecar, read_sidecar, write_sidecar

        voice = service.add_platform_voice("minimax", VoiceMeta(id="Arrogant_Miss", name="原名"))
        primary = archive.voice_dir("minimax", "MiniMax", "Arrogant_Miss", create=True)
        secondary = archive.voice_dir("minimax", "MiniMax", "嚣张小姐", create=True)

        make_wav(primary / "20261213-111459-01.wav", seconds=0.4)
        write_sidecar(
            primary,
            Sidecar(
                origin={"voice_id": voice.id, "engine": "minimax"},
                samples={"20261213-111459-01.wav": {"text": "第一句"}},
            ),
        )
        make_wav(secondary / "20261213-111459-01.wav", seconds=0.5)
        write_sidecar(
            secondary,
            Sidecar(
                origin={"voice_id": voice.id, "engine": "minimax"},
                samples={"20261213-111459-01.wav": {"text": "第二句"}},
            ),
        )

        service.scan()
        detail = service.get_voice(voice.id)
        assert detail.folder == str(primary)
        assert detail.sample_count == 2
        by_file = {s.file: s for s in detail.samples}
        assert set(by_file) == {"20261213-111459-01.wav", "20261213-111459-01-2.wav"}
        assert by_file["20261213-111459-01.wav"].text == "第一句"
        assert by_file["20261213-111459-01-2.wav"].text == "第二句"
        assert not secondary.exists()
        merged_side = read_sidecar(primary)
        assert merged_side.samples["20261213-111459-01-2.wav"]["text"] == "第二句"

        # 合并后连续读详情不得触发任何数据库写操作
        writes: list[object] = []
        original_update = service._db.update_voices_samples

        def spy_update(entries):
            writes.append(list(entries))
            return original_update(entries)

        monkeypatch.setattr(service._db, "update_voices_samples", spy_update)
        for _ in range(5):
            assert service.get_voice(voice.id).sample_count == 2
        assert writes == []

    def test_unmerged_multi_folder_fallback_does_not_rewrite_db_on_get_voice(
        self, service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """多目录合并遇 OSError 走兜底时，连续多次 get_voice 比对联合指纹后不再重复重写 SQLite。"""
        from conftest import make_wav

        import app.usecase.library as library_module
        from app.engines.base import VoiceMeta
        from app.infra import archive
        from app.infra.sidecar import Sidecar, write_sidecar

        voice = service.add_platform_voice("minimax", VoiceMeta(id="Locked_One", name="锁定"))
        dir_a = archive.voice_dir("minimax", "MiniMax", "Locked_One", create=True)
        dir_b = archive.voice_dir("minimax", "MiniMax", "锁定", create=True)
        make_wav(dir_a / "a.wav", seconds=0.4)
        make_wav(dir_b / "b.wav", seconds=0.5)
        for fld in (dir_a, dir_b):
            write_sidecar(fld, Sidecar(origin={"voice_id": voice.id, "engine": "minimax"}))

        # 模拟次目录文件被占用无法搬迁
        monkeypatch.setattr(
            library_module.shutil,
            "move",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("busy")),
        )
        service.scan()
        assert service.get_voice(voice.id).sample_count == 2

        writes: list[object] = []
        original_update = service._db.update_voices_samples

        def spy_update(entries):
            writes.append(list(entries))
            return original_update(entries)

        monkeypatch.setattr(service._db, "update_voices_samples", spy_update)
        for _ in range(5):
            assert service.get_voice(voice.id).sample_count == 2
        assert writes == []

    def test_relocate_samples_merges_collisions_when_target_exists(self, service) -> None:
        """平台改分类搬迁时目标目录已存在且有同名音频：顺延改名合并、不丢文件、清理旧目录。"""
        from conftest import make_wav

        from app.engines.base import VoiceMeta
        from app.infra import archive
        from app.infra.sidecar import Sidecar, read_sidecar, write_sidecar

        service.add_platform_voice(
            "minimax",
            VoiceMeta(id="MOV_1", name="迁移", category="旧组", archive_path=("旧组",)),
        )
        old_dir = archive.voice_dir("minimax", "MiniMax", "MOV_1", create=True, groups=("旧组",))
        new_dir = archive.voice_dir("minimax", "MiniMax", "MOV_1", create=True, groups=("新组",))
        make_wav(old_dir / "same.wav", seconds=0.4)
        write_sidecar(old_dir, Sidecar(samples={"same.wav": {"text": "旧组台词"}}))
        make_wav(new_dir / "same.wav", seconds=0.5)
        write_sidecar(new_dir, Sidecar(samples={"same.wav": {"text": "新组台词"}}))

        service.import_platform_voices(
            "minimax",
            (VoiceMeta(id="MOV_1", name="迁移", category="新组", archive_path=("新组",)),),
        )
        assert not old_dir.exists()
        assert (new_dir / "same.wav").is_file()
        assert (new_dir / "same-2.wav").is_file()
        side = read_sidecar(new_dir)
        assert side.samples["same.wav"]["text"] == "新组台词"
        assert side.samples["same-2.wav"]["text"] == "旧组台词"
