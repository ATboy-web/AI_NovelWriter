"""`genres` 最后 19 行：保存失败回滚、参数校验、隐藏语义。

## 这批判据的核心是「**回滚**」

每个 `add_*` / `remove_*` 都是「先改内存 → 再 `save()` → 失败就把内存改回去」。
回滚漏一处，用户会看到"界面显示加成功了，重启后没了" —— 而 `save()` 的失败原因
（磁盘满、只读目录）往往在重启前看不出来。

| 分支 | 错了会怎样 |
|---|---|
| `add_genre` 保存失败不回滚 | 界面显示成功，重启丢失 |
| `remove_genre` 保存失败不回滚 | 界面显示已删，重启又回来 |
| `add_tag` 保存失败不回滚 | 同上 |
| 空名/非法名不校验 | 下拉框里出现空项或带换行的项 |
| 重复隐藏只报一次 | 用户以为点了没反应 |

## ⚠️ 按实测签名写

`remove_genre` 的"隐藏"是往 `_removed_genres` 里追加，重复时返回 `reason="duplicate"`。
"""

from __future__ import annotations

import json

import pytest

from app import genres as gn


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    return gn.GenreRegistry(config_file=tmp_path / "genres.json")


CHANNEL = "male"


class TestDefaultPath:
    def test_path_under_home(self):
        """配置文件路径有唯一来源 —— 别处再拼一次必然漂移。"""
        path = gn.default_genres_file()

        assert path.name == "genres.json"
        assert path.parent.name == ".ai_novel_writer"


class TestLoadTolerance:
    def test_non_dict_tags_section_skipped(self, tmp_path):
        """`custom_tags` 的某个频道值不是 dict ⇒ 跳过（246），其余照常读。"""
        config = tmp_path / "genres.json"
        config.write_text(
            json.dumps(
                {
                    "custom_tags": {"male": "不是字典", "female": {"分类": ["标签甲"]}},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        registry = gn.GenreRegistry(config_file=config)
        registry.reload()

        assert "标签甲" in registry.tags_for("female").get("分类", [])
        assert "不是字典" not in registry.tags_for("male")


class TestGenresForDedup:
    def test_builtin_duplicate_custom_skipped(self, registry):
        """自定义题材与内置同名 ⇒ 只出现一次（329 行跳过）。

        重复的话下拉框里会出现两个同名项，用户选哪个都一样但看着像 bug。
        """
        builtin = registry.builtin_genres(CHANNEL)[0]
        registry._custom_genres.setdefault(CHANNEL, []).append(builtin)

        genres = registry.genres_for(CHANNEL)

        assert genres.count(builtin) == 1


class TestIsCustomGenre:
    def test_true_for_custom(self, registry):
        registry.add_genre(CHANNEL, "我的题材")

        assert registry.is_custom_genre(CHANNEL, "我的题材") is True

    def test_false_for_builtin(self, registry):
        builtin = registry.builtin_genres(CHANNEL)[0]

        assert registry.is_custom_genre(CHANNEL, builtin) is False


class TestAddGenreRollback:
    def test_save_failure_rolls_back(self, registry, monkeypatch):
        """保存失败要把刚加进内存的题材**删掉**（407-408）。

        不回滚的表现是"界面显示加成功，重启后没了"。
        """
        monkeypatch.setattr(registry, "save", lambda: gn.GenreResult.failed("磁盘满", reason="io_error"))

        result = registry.add_genre(CHANNEL, "加不进去的题材")

        assert result.ok is False
        assert "加不进去的题材" not in registry._custom_genres.get(CHANNEL, []), "失败后内存没回滚"


class TestRemoveGenreBranches:
    def test_empty_name_rejected(self, registry):
        """空名 ⇒ `bad_name`（421）。"""
        result = registry.remove_genre(CHANNEL, "   ")

        assert result.ok is False
        assert result.reason == "bad_name"

    def test_custom_removed_and_save_failure_passes_through(self, registry, monkeypatch):
        """删自定义题材时保存失败 ⇒ 原样返回 save 的结果（426）。"""
        registry.add_genre(CHANNEL, "要删的题材")
        monkeypatch.setattr(registry, "save", lambda: gn.GenreResult.failed("磁盘满", reason="io_error"))

        result = registry.remove_genre(CHANNEL, "要删的题材")

        assert result.ok is False
        assert result.reason == "io_error"

    def test_builtin_hidden_once(self, registry):
        """删内置题材 = 加入隐藏名单（429-432）。"""
        builtin = registry.builtin_genres(CHANNEL)[0]

        first = registry.remove_genre(CHANNEL, builtin)
        second = registry.remove_genre(CHANNEL, builtin)

        assert first.ok is True
        assert first.detail.get("hidden") is True or "隐藏" in first.message
        assert second.ok is False
        assert second.reason == "duplicate", "重复隐藏没有明确报 duplicate"

    def test_hide_save_failure_rolls_back(self, registry, monkeypatch):
        """隐藏内置题材时保存失败 ⇒ 从隐藏名单里移除（435-436）。

        不回滚的话，下次启动会被读成"已隐藏"，而这次其实没存下来。
        """
        builtin = registry.builtin_genres(CHANNEL)[0]
        monkeypatch.setattr(registry, "save", lambda: gn.GenreResult.failed("磁盘满", reason="io_error"))

        result = registry.remove_genre(CHANNEL, builtin)

        assert result.ok is False
        assert builtin not in registry._removed_genres.get(CHANNEL, []), "失败后隐藏记录没回滚"


class TestAddTagValidation:
    def test_invalid_category_rejected(self, registry):
        """分类名非法 ⇒ `bad_name`（447）—— 换行会把标签控件撑坏。"""
        result = registry.add_tag(CHANNEL, "带\n换行", "标签")

        assert result.ok is False
        assert result.reason == "bad_name"
        assert "分类名" in result.message

    def test_invalid_tag_rejected(self, registry):
        result = registry.add_tag(CHANNEL, "分类", "标签\t带制表符")

        assert result.ok is False
        assert result.reason == "bad_name"
        assert "标签名" in result.message

    def test_save_failure_rolls_back(self, registry, monkeypatch):
        """保存失败要把刚加的标签移除（460-461）。"""
        monkeypatch.setattr(registry, "save", lambda: gn.GenreResult.failed("磁盘满", reason="io_error"))

        result = registry.add_tag(CHANNEL, "新分类", "加不进去的标签")

        assert result.ok is False
        assert "加不进去的标签" not in registry.tags_for(CHANNEL).get("新分类", [])


class TestRemoveTagBranches:
    def test_missing_tag_reported(self, registry):
        """标签不存在 ⇒ `not_found`（473）。"""
        result = registry.remove_tag(CHANNEL, "不存在的分类", "不存在的标签")

        assert result.ok is False
        assert result.reason == "not_found"

    def test_save_failure_passes_through(self, registry, monkeypatch):
        """删标签时保存失败 ⇒ 原样返回（479）。"""
        registry.add_tag(CHANNEL, "分类甲", "标签甲")
        monkeypatch.setattr(registry, "save", lambda: gn.GenreResult.failed("磁盘满", reason="io_error"))

        result = registry.remove_tag(CHANNEL, "分类甲", "标签甲")

        assert result.ok is False
        assert result.reason == "io_error"

    def test_builtin_tag_cannot_be_removed(self, registry):
        """内置标签不能删（提示改用自定义）—— 删了会让所有依赖它的老配置失配。"""
        cats = registry.builtin_tags(CHANNEL)
        category = next(iter(cats))
        tag = cats[category][0]

        result = registry.remove_tag(CHANNEL, category, tag)

        assert result.ok is False
        assert result.reason == "builtin"


class TestRestoreHiddenGenre:
    """隐藏内置题材后「再次添加同名」= 恢复显示（397-398 的回滚分支）。

    这条路径的顺序**很关键**：必须先查"是否曾被隐藏"，再查"是否内置"。
    反过来的话恢复请求会命中 `already_builtin` 被拒绝 ——
    界面承诺的"再次添加同名即可恢复"就变成空话（注释里记着实测踩到过）。
    """

    def test_re_adding_hidden_genre_restores_it(self, registry):
        builtin = registry.builtin_genres(CHANNEL)[0]
        registry.remove_genre(CHANNEL, builtin)
        assert builtin not in registry.genres_for(CHANNEL)

        result = registry.add_genre(CHANNEL, builtin)

        assert result.ok is True, f"恢复失败：{result.message}"
        assert builtin in registry.genres_for(CHANNEL), "恢复后仍不显示"

    def test_restore_save_failure_rolls_back(self, registry, monkeypatch):
        """恢复时保存失败 ⇒ 把名字**放回**隐藏名单（397-398）。

        不回滚的话：界面显示"已恢复"，但磁盘上仍是隐藏状态，重启就没了。
        """
        builtin = registry.builtin_genres(CHANNEL)[0]
        registry.remove_genre(CHANNEL, builtin)
        monkeypatch.setattr(registry, "save", lambda: gn.GenreResult.failed("磁盘满", reason="io_error"))

        result = registry.add_genre(CHANNEL, builtin)

        assert result.ok is False
        assert builtin in registry._removed_genres.get(CHANNEL, []), "失败后隐藏记录没回滚，恢复状态丢失"
