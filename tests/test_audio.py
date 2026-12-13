"""历史：三处来源的索引、入库与移入回收站。

走真实文件：生成的样例与缓存产物由 :func:`archive.write_audio` 落盘，录音直接写进
录音目录，扫描根用 ``demo_library``。测的是"盘上的东西经接口变成列表、入库真的复制、
删除真的进回收站"，不测前端。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.infra import archive, recordings
from app.infra.sidecar import SIDECAR_NAME, read_sidecar
from app.usecase import audio as audio_uc


@pytest.fixture()
def audio_lib(service, demo_library: Path, tmp_path: Path):
    """一段生成样例、一条缓存产物、一段内录、一段麦克风录音。"""
    from conftest import make_wav

    make_wav(tmp_path / "seed.wav", seconds=0.4)
    data = (tmp_path / "seed.wav").read_bytes()
    service.save_folders([str(demo_library)])
    archive.write_audio(
        "mimo",
        "MiMo",
        "冰糖",
        data,
        fmt="wav",
        voice_id="mimo:冰糖",
        text="你好，世界。",
        emotion="开心",
    )
    archive.write_audio(
        "mimo",
        "MiMo",
        "冰糖",
        data,
        fmt="wav",
        voice_id="mimo:冰糖",
        text="生成页跑出来的。",
        as_sample=False,
    )
    (recordings.root() / "内录-20260101-000000.wav").write_bytes(data)
    (recordings.root() / "录音-20260101-000100.wav").write_bytes(data)
    audio_uc.forget()
    return service


class TestIndex:
    def test_three_sources_are_one_list(self, audio_lib):
        result = audio_uc.index()
        assert result["counts"] == {"all": 4, "record": 1, "loopback": 1, "engine": 2}
        assert result["engines"] == [{"label": "MiMo", "count": 2}]
        assert result["unabsorbed"] == 4
        assert {row["source"] for row in result["data"]} == {"engine", "loopback", "record"}

    def test_urls_point_at_the_existing_endpoints(self, audio_lib):
        rows = {row["source"]: row for row in audio_uc.index()["data"]}
        assert rows["engine"]["url"].startswith("/api/v1/generated/")
        assert rows["loopback"]["url"].startswith("/api/v1/recordings/")

    def test_filters(self, audio_lib):
        engine = audio_uc.index(source="engine")
        assert engine["total"] == 2
        assert all(row["source"] == "engine" for row in engine["data"])
        assert audio_uc.index(source="engine", engine="MiniMax")["total"] == 0
        assert audio_uc.index(q="你好")["total"] == 1
        assert audio_uc.index(status="no")["total"] == 4
        assert audio_uc.index(status="yes")["total"] == 0


class TestAbsorb:
    def test_absorbs_into_existing_voice(self, audio_lib):
        item = next(row for row in audio_uc.index()["data"] if row["source"] == "engine")
        hutao = next(voice for voice in audio_lib.list_voices() if voice.name == "胡桃")
        done = audio_uc.absorb(
            audio_lib, [item["id"]], {"kind": "voice", "voice_id": hutao.id, "emotion": "平静"}
        )
        assert done[0]["voice_id"] == hutao.id
        target = Path(hutao.folder) / item["file"]
        assert target.is_file()
        assert target.stat().st_size == Path(item["path"]).stat().st_size
        sample = read_sidecar(Path(hutao.folder)).samples[item["file"]]
        assert sample["text"] == item["text"]
        assert sample["emotion"] == "平静"
        # 目标音色只记核心字段：历史条目的定位串不进样例记录。
        assert "source" not in sample
        assert set(sample) <= {"text", "emotion", "tags", "params", "duration", "bytes", "absorbed"}

        again = audio_uc.index()
        assert again["unabsorbed"] == 3
        assert again["data"][0]["absorbed"][0]["voice_id"] == hutao.id

        # 索引当场跟上：不扫描也能看到新样例。
        voice = audio_lib.get_voice(hutao.id)
        assert item["file"] in {sample.file for sample in voice.samples}

    def test_absorb_twice_is_idempotent(self, audio_lib):
        item = next(row for row in audio_uc.index()["data"] if row["source"] == "engine")
        hutao = next(voice for voice in audio_lib.list_voices() if voice.name == "胡桃")
        target = {"kind": "voice", "voice_id": hutao.id}
        audio_uc.absorb(audio_lib, [item["id"]], target)
        audio_uc.absorb(audio_lib, [item["id"]], target)
        files = [path.name for path in Path(hutao.folder).iterdir() if path.suffix == ".wav"]
        assert files.count(item["file"]) == 1
        assert len(read_sidecar(Path(hutao.folder)).samples) == 1

    def test_new_voice_lands_in_its_folder(self, audio_lib, demo_library: Path):
        item = next(row for row in audio_uc.index()["data"] if row["source"] == "loopback")
        done = audio_uc.absorb(
            audio_lib,
            [item["id"]],
            {
                "kind": "new",
                "name": "新录",
                "folder": str(demo_library / "原神"),
                "gender": "female",
                "main_sample": True,
            },
        )
        folder = demo_library / "原神" / "新录"
        assert done[0]["voice_id"]
        assert (folder / item["file"]).is_file()
        side = read_sidecar(folder)
        assert side.display == "新录"
        assert side.gender == "female"
        assert side.main_sample == item["file"]
        # 本地音色不写归属：自己的目录不是谁的样例目录。
        assert not side.origin.get("voice_id")

        # 不扫描就看得见：列表、左栏计数、详情三处口径一致。
        voice = next(v for v in audio_lib.list_voices() if v.shown_name == "新录")
        assert voice.sample_count == 1
        assert voice.main_sample == item["file"]
        tree = audio_lib.tree()
        assert sum(root["total"] for root in tree["roots"]) >= 1
        detail = audio_lib.get_voice(voice.id)
        assert item["file"] in {sample.file for sample in detail.samples}

    def test_self_origin_does_not_hide_the_voice(self, audio_lib):
        """历史坏账：sidecar 里指着自己的 origin 不再把整条音色藏掉。"""
        hutao = next(voice for voice in audio_lib.list_voices() if voice.name == "胡桃")
        side = read_sidecar(Path(hutao.folder))
        side.origin = {"voice_id": hutao.id, "engine": "mimo"}
        from app.infra.sidecar import write_sidecar

        write_sidecar(Path(hutao.folder), side)
        assert any(voice.id == hutao.id for voice in audio_lib.list_voices())

    def test_origin_without_voice_is_rejected(self, audio_lib):
        item = next(row for row in audio_uc.index()["data"] if row["source"] == "record")
        with pytest.raises(audio_uc.AudioError) as error:
            audio_uc.absorb(audio_lib, [item["id"]], {"kind": "origin"})
        assert error.value.code == "target_required"

    def test_unknown_audio_is_not_found(self, audio_lib):
        with pytest.raises(audio_uc.AudioError) as error:
            audio_uc.absorb(audio_lib, ["gen/mimo/不存在/x.wav"], {"kind": "origin"})
        assert error.value.code == "audio_not_found"


class TestDiscard:
    def test_generated_audio_goes_to_trash(self, audio_lib):
        item = next(row for row in audio_uc.index()["data"] if row["source"] == "engine")
        removed = audio_uc.discard([item["id"]])
        assert removed == 1
        assert not Path(item["path"]).exists()
        assert audio_uc.index()["counts"]["engine"] == 1

    def test_recording_goes_to_trash(self, audio_lib):
        item = next(row for row in audio_uc.index()["data"] if row["source"] == "loopback")
        audio_uc.discard([item["id"]])
        assert not Path(item["path"]).exists()
        assert audio_uc.index()["counts"]["loopback"] == 0


class TestHttp:
    def test_list_endpoint(self, client, audio_lib):
        response = client.get("/api/v1/audio")
        assert response.status_code == 200
        payload = response.json()
        assert payload["object"] == "list"
        assert payload["counts"]["all"] == 4

    def test_absorb_endpoint_reports_bad_target(self, client, audio_lib):
        item = next(row for row in audio_uc.index()["data"] if row["source"] == "engine")
        response = client.post(
            "/api/v1/audio/absorb", json={"ids": [item["id"]], "target": {"kind": "voice"}}
        )
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "target_required"

    def test_delete_endpoint(self, client, audio_lib):
        item = next(row for row in audio_uc.index()["data"] if row["source"] == "engine")
        response = client.request("DELETE", "/api/v1/audio", json={"ids": [item["id"]]})
        assert response.status_code == 200
        assert response.json()["removed"] == 1

    def test_sidecar_is_the_same_file_the_library_reads(self, audio_lib):
        item = next(row for row in audio_uc.index()["data"] if row["source"] == "engine")
        folder = Path(item["folder"])
        assert (folder / SIDECAR_NAME).is_file()


class TestNestedGroupsAndDurationPriority:
    """嵌套归档分组全量可见、URL/ID 往返一致，以及时长三级读取顺序。"""

    def test_nested_archive_groups_are_indexed_playable_and_deletable(
        self, client, service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from conftest import make_wav

        make_wav(tmp_path / "seed.wav", seconds=0.4)
        data = (tmp_path / "seed.wav").read_bytes()

        # 两层分组（旁白叙事/<voice>）+ 设计音色（设计音色/<voice>）+ 更深层级（A/B/<voice>）
        rel1, p1 = archive.write_audio(
            "minimax",
            "MiniMax",
            "林晚",
            data,
            fmt="wav",
            voice_id="minimax:lw",
            groups=("旁白叙事",),
        )
        rel2, p2 = archive.write_audio(
            "minimax",
            "MiniMax",
            "自定义音色",
            data,
            fmt="wav",
            voice_id="minimax:design",
            groups=("设计音色",),
        )
        rel3, p3 = archive.write_audio(
            "minimax",
            "MiniMax",
            "深层音色",
            data,
            fmt="wav",
            voice_id="minimax:deep",
            groups=("一级", "二级"),
        )
        audio_uc.forget()

        listed = audio_uc.index(source="engine")
        by_path = {row["path"]: row for row in listed["data"]}
        assert str(p1) in by_path
        assert str(p2) in by_path
        assert str(p3) in by_path

        assert by_path[str(p1)]["id"] == f"gen/minimax/旁白叙事/林晚/{p1.name}"
        assert by_path[str(p2)]["id"] == f"gen/minimax/设计音色/自定义音色/{p2.name}"
        assert by_path[str(p3)]["id"] == f"gen/minimax/一级/二级/深层音色/{p3.name}"

        # 每条 URL 都能经 GET /api/v1/generated 正常取回
        for rel, path in ((rel1, p1), (rel2, p2), (rel3, p3)):
            url = by_path[str(path)]["url"]
            assert url == archive.generated_url(rel, "minimax")
            assert client.get(url).status_code == 200

        # 多级相对路径的 id 可正确删除，越界 id 仍被拒绝
        monkeypatch.setattr(archive, "move_to_trash", lambda target: Path(target).unlink())
        assert audio_uc.discard([by_path[str(p3)]["id"]]) == 1
        assert not p3.exists()
        with pytest.raises(audio_uc.AudioError) as err:
            audio_uc.discard(["gen/minimax/../../config.json"])
        assert err.value.status == 404

    def test_duration_priority_lookup_then_sidecar_bytes_then_probe(
        self, data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.infra import sidecar as sidecar_mod

        folder = archive.voice_dir("minimax", "MiniMax", "测时长")
        audio_path = folder / "20261213-100000-01.mp3"
        audio_path.write_bytes(b"fake-mp3-12345")

        probed_calls: list[Path] = []
        monkeypatch.setattr(
            audio_uc,
            "probe_duration_cached",
            lambda p, ffprobe_path="": (probed_calls.append(p), 9.9)[1],
        )

        # 1) duration_lookup 命中时最优先，不读 sidecar 也不跑 probe
        sidecar_mod.write_sidecar(
            folder,
            sidecar_mod.Sidecar(
                samples={
                    audio_path.name: {
                        "text": "hi",
                        "duration": 2.5,
                        "bytes": audio_path.stat().st_size,
                    }
                }
            ),
        )
        audio_uc.forget()
        res1 = audio_uc.index(duration_lookup=lambda _p: 4.2)
        assert res1["data"][0]["duration"] == pytest.approx(4.2)
        assert probed_calls == []

        # 2) duration_lookup 未命中（0.0）时，sidecar 字节数校验通过则采用 sidecar
        audio_uc.forget()
        res2 = audio_uc.index(duration_lookup=lambda _p: 0.0)
        assert res2["data"][0]["duration"] == pytest.approx(2.5)
        assert probed_calls == []

        # 3) sidecar 字节数校验不通过时，回落 probe_duration_cached
        sidecar_mod.write_sidecar(
            folder,
            sidecar_mod.Sidecar(
                samples={
                    audio_path.name: {
                        "text": "hi",
                        "duration": 2.5,
                        "bytes": 999999,
                    }
                }
            ),
        )
        audio_uc.forget()
        res3 = audio_uc.index(duration_lookup=lambda _p: 0.0)
        assert res3["data"][0]["duration"] == pytest.approx(9.9)
        assert probed_calls == [audio_path]

    def test_scan_reads_load_config_once_for_ffprobe(
        self, data_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.infra.config import Config

        for name in ("音色甲", "音色乙"):
            folder = archive.voice_dir("minimax", "MiniMax", name)
            (folder / "20261213-100000-01.mp3").write_bytes(b"mp3")

        calls = {"n": 0}
        real_load = audio_uc.load_config

        def counting_load() -> Config:
            calls["n"] += 1
            return real_load()

        monkeypatch.setattr(audio_uc, "load_config", counting_load)
        monkeypatch.setattr(audio_uc, "probe_duration_cached", lambda _p, ffprobe_path="": 1.0)
        audio_uc.forget()
        audio_uc.index()
        # _scan 只调一次 load_config()，加上 _engine_rows() / archive.engine_root() 可能读取，
        # 这里确认每条音频文件循环内不再重复调用 load_config()
        first_calls = calls["n"]

        for idx in range(5):
            (archive.voice_dir("minimax", "MiniMax", "音色甲") / f"20261213-10000{idx}-02.mp3").write_bytes(b"mp3")
        calls["n"] = 0
        audio_uc.forget()
        audio_uc.index()
        assert calls["n"] == first_calls


class TestPlatformVoiceSyncFromHistory:
    """历史页入库到平台音色、删除平台音色生成样例时同步 hub.db。"""

    def test_absorb_recording_into_platform_voice_updates_list_voices_and_origin(
        self, client, library, tmp_path: Path
    ) -> None:
        from conftest import make_wav

        from app.engines.base import VoiceMeta

        make_wav(tmp_path / "rec.wav", seconds=0.4)
        (recordings.root() / "录音-20261213-120000.wav").write_bytes(
            (tmp_path / "rec.wav").read_bytes()
        )
        voice = library.add_platform_voice("minimax", VoiceMeta(id="MX_ABS", name="平台收音"))
        audio_uc.forget()

        rec_item = next(row for row in audio_uc.index()["data"] if row["source"] == "record")
        resp = client.post(
            "/api/v1/audio/absorb",
            json={
                "ids": [rec_item["id"]],
                "target": {"kind": "voice", "voice_id": voice.id, "main_sample": True},
            },
        )
        assert resp.status_code == 200, resp.text
        done = resp.json()["data"][0]

        listed = library.list_voices(source="minimax")
        assert len(listed) == 1
        assert listed[0].sample_count == 1
        assert listed[0].main_sample == done["file"]
        assert listed[0].folder

        side = read_sidecar(Path(listed[0].folder))
        assert side.origin == {"voice_id": voice.id, "engine": "minimax"}

        detail = library.get_voice(voice.id)
        assert [s.file for s in detail.samples] == [done["file"]]
        assert client.get(f"/api/v1/audio/{voice.id}/{done['file']}").status_code == 200

    def test_discard_platform_sample_syncs_hub_db_and_clears_last_sample(
        self, client, library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from conftest import make_wav

        from app.engines.base import VoiceMeta

        make_wav(tmp_path / "seed.wav", seconds=0.4)
        data = (tmp_path / "seed.wav").read_bytes()
        voice = library.add_platform_voice("minimax", VoiceMeta(id="MX_DEL", name="删样平台"))
        _r1, p1 = archive.write_audio(
            "minimax", "MiniMax", voice.name, data, fmt="wav", voice_id=voice.id, text="第一句"
        )
        _r2, p2 = archive.write_audio(
            "minimax", "MiniMax", voice.name, data, fmt="wav", voice_id=voice.id, text="第二句"
        )
        library.sync_voice_samples(voice.id, p2.parent)
        audio_uc.forget()
        monkeypatch.setattr(archive, "move_to_trash", lambda target: Path(target).unlink())

        assert library.list_voices(source="minimax")[0].sample_count == 2

        by_file = {row["file"]: row for row in audio_uc.index(source="engine")["data"]}
        resp1 = client.request("DELETE", "/api/v1/audio", json={"ids": [by_file[p2.name]["id"]]})
        assert resp1.status_code == 200, resp1.text
        after1 = library.list_voices(source="minimax")[0]
        assert after1.sample_count == 1
        assert after1.main_sample == p1.name
        assert client.get(f"/api/v1/audio/{voice.id}/{p2.name}").status_code == 404
        assert client.get(f"/api/v1/audio/{voice.id}/{p1.name}").status_code == 200

        resp2 = client.request("DELETE", "/api/v1/audio", json={"ids": [by_file[p1.name]["id"]]})
        assert resp2.status_code == 200, resp2.text
        after2 = library.list_voices(source="minimax")[0]
        assert after2.sample_count == 0
        assert after2.main_sample == ""
        assert after2.folder == ""

    def test_history_resolves_platform_voice_display_name_and_batches_durations(
        self, client, library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """历史页把平台目录 id 还原成库内音色显示名，且时长走批量查库与写回。"""
        from conftest import make_wav

        from app.engines.base import VoiceMeta

        make_wav(tmp_path / "seed.wav", seconds=0.5)
        data = (tmp_path / "seed.wav").read_bytes()
        voice = library.add_platform_voice("minimax", VoiceMeta(id="voc_abc123", name="墨香少女"))
        archive.write_audio(
            "minimax", "MiniMax", voice.name, data, fmt="wav", voice_id=voice.id, as_sample=True
        )
        archive.write_audio(
            "minimax", "MiniMax", voice.name, data, fmt="wav", voice_id="", as_sample=False
        )
        audio_uc.forget()

        calls = {"batch": 0, "single": 0}
        orig_batch = library.durations_of

        def counting_batch(paths):
            calls["batch"] += 1
            return orig_batch(paths)

        monkeypatch.setattr(library, "durations_of", counting_batch)
        monkeypatch.setattr(
            library,
            "duration_of",
            lambda _p: calls.__setitem__("single", calls["single"] + 1) or 0.0,
        )

        resp = client.get("/api/v1/audio", params={"source": "engine"})
        assert resp.status_code == 200, resp.text
        rows = resp.json()["data"]
        assert len(rows) == 2
        # 无论样例目录（带 origin.voice_id）还是缓存目录（仅目录名 = voc_abc123）都显示人名。
        assert all(row["voice_name"] == "墨香少女" for row in rows)
        assert calls["batch"] == 1
        assert calls["single"] == 0

        # 改名后即使命中历史索引缓存，也立刻显示最新音色名。
        library.update_voice(voice.id, {"display": "清风少年"})
        resp2 = client.get("/api/v1/audio", params={"source": "engine", "q": "清风少年"})
        assert resp2.status_code == 200, resp2.text
        assert resp2.json()["total"] == 2
        assert all(row["voice_name"] == "清风少年" for row in resp2.json()["data"])



