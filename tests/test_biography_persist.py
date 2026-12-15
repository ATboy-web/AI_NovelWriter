"""`app/biography.py` 里传记落盘函数（从 `biography_panel` 搬来）的测试。

## 这组用例锁住什么

面板层原来自己 `from app.storage import atomic_write_json, atomic_write_text, ...`
（分层基线最后 1 项）。搬到 `app/biography.py` 后行为必须等价：
- **txt + json 一起写**（`save_biography`）：先建目录，txt 用于导出、json 是结构化源；
- **只写 txt**（`save_biography_text`）：导出按钮用，写失败按 `OSError` 抛；
- **故事线只追加**（`append_story_arcs`）：按标题去重、保留已有内容与 `notes`，
  绝不覆盖作者写过的段；
- **角色档案回退读**（`load_character_profiles`）：非 dict 脏值归一成空档案、
  缺失/损坏返回空表（面板只用它列树，不该抛错）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.biography as bio


def _novel(tmp_path: Path) -> Path:
    novel = tmp_path / "试作"
    novel.mkdir()
    return novel


class TestBiographyPaths:
    def test_paths_use_sanitized_name(self, tmp_path):
        txt, js = bio.biography_paths(tmp_path, "甲/乙")

        assert txt.parent == tmp_path / bio.BIOGRAPHIES_DIR
        assert js.parent == txt.parent
        assert txt.name.endswith("_传记.txt")
        assert txt.name[: -len("_传记.txt")] == js.stem


class TestSaveBiography:
    def test_writes_txt_and_structured_json(self, tmp_path):
        novel = _novel(tmp_path)
        payload = {"name": "甲", "sections": [{"title": "出身", "content": "内容"}]}

        txt_path, json_path = bio.save_biography(novel, "甲", "## 出身\n内容", payload)

        assert txt_path.read_text(encoding="utf-8") == "## 出身\n内容"
        assert json.loads(json_path.read_text(encoding="utf-8")) == payload

    def test_creates_biographies_dir_when_missing(self, tmp_path):
        novel = _novel(tmp_path)

        txt_path, json_path = bio.save_biography(novel, "乙", "正文", {"name": "乙"})

        assert txt_path.is_file() and json_path.is_file()

    def test_oserror_propagates(self, tmp_path, monkeypatch):
        novel = _novel(tmp_path)

        def boom(*args, **kwargs):
            raise OSError("磁盘满了")

        monkeypatch.setattr(bio, "atomic_write_text", boom)

        with pytest.raises(OSError, match="磁盘满了"):
            bio.save_biography(novel, "甲", "正文", {"name": "甲"})


class TestSaveBiographyText:
    def test_writes_only_txt(self, tmp_path):
        novel = _novel(tmp_path)

        path = bio.save_biography_text(novel, "甲", "只有正文")

        assert path.read_text(encoding="utf-8") == "只有正文"
        assert not (novel / bio.BIOGRAPHIES_DIR / "甲.json").exists()

    def test_write_error_propagates(self, tmp_path, monkeypatch):
        novel = _novel(tmp_path)

        def boom(*args, **kwargs):
            raise OSError("无权限")

        monkeypatch.setattr(bio, "atomic_write_text", boom)

        with pytest.raises(OSError, match="无权限"):
            bio.save_biography_text(novel, "甲", "正文")


class TestAppendStoryArcs:
    def test_creates_story_file_with_new_arcs(self, tmp_path):
        novel = _novel(tmp_path)

        added, total = bio.append_story_arcs(
            novel,
            "甲",
            [{"title": "出身", "content": "x"}, {"title": "转折", "content": "y"}],
        )

        assert (added, total) == (2, 2)
        data = json.loads((novel / bio.STORIES_DIR / "甲.json").read_text(encoding="utf-8"))
        assert data["name"] == "甲"
        assert [a["title"] for a in data["story_arcs"]] == ["出身", "转折"]

    def test_appends_without_overwriting_existing_and_dedupes_by_title(self, tmp_path):
        novel = _novel(tmp_path)
        stories = novel / bio.STORIES_DIR
        stories.mkdir(parents=True)
        (stories / "甲.json").write_text(
            json.dumps(
                {
                    "name": "甲",
                    "notes": "作者备注",
                    "story_arcs": [
                        {"title": "出身", "content": "旧内容"},
                        "脏数据不是字典",
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        added, total = bio.append_story_arcs(
            novel,
            "甲",
            [{"title": "出身", "content": "新内容"}, {"title": "转折", "content": "追加段"}],
        )

        assert (added, total) == (1, 2), "同名段不重复追加；脏数据不计入合并结果"
        data = json.loads((stories / "甲.json").read_text(encoding="utf-8"))
        assert data["notes"] == "作者备注"
        assert data["story_arcs"][0] == {"title": "出身", "content": "旧内容"}, "已有段必须原样保留"
        assert data["story_arcs"][1] == {"title": "转折", "content": "追加段"}

    def test_write_error_propagates(self, tmp_path, monkeypatch):
        novel = _novel(tmp_path)

        def boom(*args, **kwargs):
            raise OSError("只读文件系统")

        monkeypatch.setattr(bio, "atomic_write_json", boom)

        with pytest.raises(OSError, match="只读文件系统"):
            bio.append_story_arcs(novel, "甲", [{"title": "出身", "content": "x"}])


class TestLoadCharacterProfiles:
    def test_reads_profiles_and_normalizes_non_dict_values(self, tmp_path):
        novel = _novel(tmp_path)
        (novel / "memory").mkdir()
        (novel / "memory" / "characters.json").write_text(
            json.dumps({"甲": {"name": "甲"}, "乙": "脏值"}, ensure_ascii=False),
            encoding="utf-8",
        )

        profiles = bio.load_character_profiles(novel)

        assert profiles == {"甲": {"name": "甲"}, "乙": {}}

    @pytest.mark.parametrize("novel_dir", [None, ""])
    def test_without_novel_dir_returns_empty(self, novel_dir):
        assert bio.load_character_profiles(novel_dir) == {}

    def test_missing_or_corrupt_returns_empty(self, tmp_path):
        novel = _novel(tmp_path)
        assert bio.load_character_profiles(novel) == {}

        (novel / "memory").mkdir()
        (novel / "memory" / "characters.json").write_text("{坏", encoding="utf-8")
        assert bio.load_character_profiles(novel) == {}

    def test_non_dict_payload_returns_empty(self, tmp_path):
        novel = _novel(tmp_path)
        (novel / "memory").mkdir()
        (novel / "memory" / "characters.json").write_text('["甲"]', encoding="utf-8")

        assert bio.load_character_profiles(novel) == {}
