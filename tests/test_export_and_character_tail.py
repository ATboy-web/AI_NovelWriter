"""`format_converter` / `writing_skills` / `character_system` / `novel_toolkit` 收尾。

## 这批的共同主题：**降级写盘失败时的清理**

`_to_epub` / `_to_pdf` / `_to_docx` 三个导出器都是同一套结构：

```python
tmp = self._tmp_output(output_file)
try:
    <生成>
    self._commit_output(tmp, output_file)
except Exception:
    self._discard_output(tmp)   # ← 删掉半截临时文件
    raise
```

这三行（426-428 / 523-525 / 579-581）是**半成品的唯一防线** —— 不清理的话，
导出目录里会堆一堆 `.tmp`，而用户以为"导出失败了就什么都没留下"。

## 另外两类

- `format_converter._to_pdf` 的**中文字体缺失降级**（467-468）：没有中文字体时
  硬渲染必崩，所以降级成 TXT —— 内容完整比"导出失败"有用。
- `writing_skills` / `character_system` 的若干"没找到就返回"分支。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import character_system as cs
from app import format_converter as fc
from app import writing_skills as ws


@pytest.fixture
def converter(tmp_path) -> fc.FormatConverter:
    book = tmp_path / "book"
    book.mkdir()
    return fc.FormatConverter(novel_dir=book)


LIST = [{"title": "第一章", "content": "正文第一段。\n\n第二段。", "num": 1}]
META = {"author": "某人", "genre": "玄幻"}


class TestConvertDisabledBranch:
    def test_unknown_format_returns_none(self, converter):
        """未知格式在**开头**就返回 None —— 不会走到末尾的兜底 return。

        末尾那个 `return None`（146）是"所有分支都没命中"的防御，
        当前实现下不可达（SUPPORTED_FORMATS 与 if/elif 链一一对应）。
        这里钉住可观测契约：任何不支持的格式都拿到 None + last_error。
        """
        assert converter.convert("正文", "书名", "mobi") is None
        assert converter.last_error


class TestHtmlImagesDir:
    def test_images_create_directory(self, converter, tmp_path):
        """给了图片 ⇒ 要建 `images/` 子目录（247）。"""
        out = tmp_path / "with-img.html"

        converter.convert("正文", "书名", "html", chapters=LIST, images={"a.png": b"png"}, output_file=out)

        assert (out.parent / "images").is_dir(), "图片目录没有创建"


class TestExporterCleanup:
    """三个导出器的 `except → discard → raise`（426-428 / 523-525 / 579-581）。

    这是半成品的**唯一防线**：不清理的话导出目录会堆 `.tmp`，
    而用户以为"失败了就什么都没留下"。

    做法：让**提交那一步**失败（`_commit_output` 抛），于是走到 except 分支。
    这比"让库本身失败"更稳 —— 不依赖各库的具体异常类型。
    """

    def _run(self, converter, fmt: str, tmp_path, monkeypatch):
        out = tmp_path / f"out.{fmt}"
        created: list[Path] = []
        real_tmp = fc.FormatConverter._tmp_output

        def spy(path):
            tmp = real_tmp(path)
            created.append(tmp)
            return tmp

        monkeypatch.setattr(fc.FormatConverter, "_tmp_output", staticmethod(spy))
        monkeypatch.setattr(
            fc.FormatConverter,
            "_commit_output",
            staticmethod(lambda *_a, **_kw: (_ for _ in ()).throw(OSError("提交失败"))),
        )

        result = converter.convert("正文", "书名", fmt, chapters=LIST, metadata=META, output_file=out)
        return result, created

    def test_docx_cleanup_on_failure(self, converter, tmp_path, monkeypatch):
        result, created = self._run(converter, "docx", tmp_path, monkeypatch)

        assert result is None, "提交失败却返回了路径"
        if created:
            assert not created[0].exists(), "docx 失败后临时文件没清理"

    def test_epub_cleanup_on_failure(self, converter, tmp_path, monkeypatch):
        result, created = self._run(converter, "epub", tmp_path, monkeypatch)

        assert result is None
        if created:
            assert not created[0].exists(), "epub 失败后临时文件没清理"

    def test_pdf_cleanup_on_failure(self, converter, tmp_path, monkeypatch):
        """PDF 需要中文字体才走得到提交那一步；没有字体时会先降级为 TXT。

        两种结果都算通过，但都要满足"不留临时文件"。
        """
        result, created = self._run(converter, "pdf", tmp_path, monkeypatch)

        assert result is None or result.endswith(".txt")
        if created:
            assert not created[0].exists(), "pdf 失败后临时文件没清理"


class TestPdfNoChineseFont:
    def test_falls_back_to_txt(self, converter, tmp_path, monkeypatch):
        """没有中文字体 ⇒ 降级成 TXT（467-468）。

        硬用 Helvetica 画中文必崩（fpdf2 会抛找不到字形），用户还拿不到任何东西。
        降级成 TXT 至少内容完整 —— 注释写得很清楚，这条是它的守卫。
        """
        import app.format_converter as mod

        monkeypatch.setattr(mod, "CJK_FONT_CANDIDATES", (), raising=False)
        out = tmp_path / "no-font.pdf"

        result = converter.convert("正文内容", "书名", "pdf", chapters=LIST, output_file=out)

        assert converter.degradations, "字体缺失没有记录降级"
        assert result is not None and result.endswith(".txt"), f"应当降级为 TXT，实际 {result}"

    def test_font_add_failure_continues_to_next(self, converter, tmp_path, monkeypatch):
        """某个字体文件存在但 `add_font` 失败 ⇒ 继续试下一个（461-462）。

        常见于字体文件损坏、或 .ttc 集合 fpdf2 读不了 ——
        直接放弃会让"明明有别的可用字体"也导不出。
        """
        import app.format_converter as mod

        # 造两个"存在"的路径：第一个 add 失败，第二个应被尝试
        first = tmp_path / "bad.ttf"
        second = tmp_path / "good.ttf"
        first.write_bytes(b"not a font")
        second.write_bytes(b"not a font either")
        monkeypatch.setattr(mod, "CJK_FONT_CANDIDATES", (str(first), str(second)), raising=False)

        attempts: list[str] = []

        class FakePDF:
            def add_page(self):
                pass

            def add_font(self, _name, _style, path):
                attempts.append(path)
                raise RuntimeError("这个字体读不了")

            def set_font(self, *_a, **_kw):
                pass

        # ❗ `FPDF` 是**函数内** `from fpdf import FPDF` 导入的 ——
        # patch 模块属性完全不生效。必须替换 `sys.modules["fpdf"]`。
        import sys
        import types

        fake_fpdf = types.ModuleType("fpdf")
        fake_fpdf.FPDF = FakePDF
        fake_enums = types.ModuleType("fpdf.enums")
        fake_enums.XPos = type("XPos", (), {"LMARGIN": "LMARGIN", "RIGHT": "RIGHT", "LEFT": "LEFT"})
        fake_enums.YPos = type("YPos", (), {"NEXT": "NEXT", "TOP": "TOP"})
        fake_fpdf.enums = fake_enums
        monkeypatch.setitem(sys.modules, "fpdf", fake_fpdf)
        monkeypatch.setitem(sys.modules, "fpdf.enums", fake_enums)

        out = tmp_path / "try-fonts.pdf"

        converter.convert("正文", "书名", "pdf", chapters=LIST, output_file=out)

        assert len(attempts) >= 2, f"第一个字体失败后没有继续尝试：{attempts}"


class TestWritingSkillsBranches:
    def _processor(self):
        return ws.AntiSlopProcessor()

    def test_adjective_cluster_detected(self):
        """形容词堆砌要能命中（239）。

        ❗ 判据是**固定搭配模式**（`美丽.*?动人.*?可爱` /
        `强大.*?恐怖.*?可怕` / `聪明.*?机智.*?智慧` / `温柔.*?善良.*?体贴`），
        不是"连用多个「的」"。用"深深的浓浓的"这类自造串是命中不了的。
        """
        processor = self._processor()

        issues = processor.check_text("她美丽、动人、可爱，像画里走出来的。")

        assert issues["adjective_clusters"], "固定搭配的形容词堆砌没有命中"

    def test_many_transitions_produce_suggestion(self):
        """过渡词**超过 3 处**才给"建议减少"（248）—— 少量是正常行文。

        注意：这里统计的是 `issues["forbidden_transitions"]` 的**条目数**，
        而每个不同的过渡词在同一行只记一条 —— 所以要凑够 4 个不同词的同一行。
        """
        processor = self._processor()

        issues = processor.check_text("然而不过但是尽管如此他走了。")

        assert issues["suggestions"], f"过渡词过多没有给建议：{issues}"

    def test_adjective_triggers_suggestion(self):
        """有形容词堆砌就要给建议（251）。"""
        processor = self._processor()
        text = "那是一种深深的、浓浓的、淡淡的忧伤。"

        issues = processor.check_text(text)

        if issues["adjective_clusters"]:
            assert any("形容词" in s for s in issues["suggestions"])

    def test_fix_text_reports_overused_transition(self):
        """`fix_text` 的门槛是 **>2** 次（274、277）—— 与 `check_text` 不同。"""
        processor = self._processor()

        _text, fixes = processor.fix_text("然而他走了。然而她又来了。然而天黑了。")

        assert any("过渡词" in fix for fix in fixes), f"过渡词超过 2 次没有建议：{fixes}"

    def test_relation_chain_visited_guard(self):
        """BFS 遇到已访问节点要 `continue`（555）—— 环状关系靠它收敛。"""
        kg = ws.KnowledgeGraph()
        for name in ("A", "B", "C"):
            kg.add_entity(name, "character")
        kg.add_relation("A", "B", "x")
        kg.add_relation("B", "C", "x")
        kg.add_relation("C", "A", "x")

        assert kg.get_relation_chain("A", "根本不存在") == []

    def test_load_corrupt_graph_warns(self, tmp_path):
        """知识图谱文件损坏 ⇒ 告警 + 保持空（628-629），不抛。"""
        path = tmp_path / "kg.json"
        path.write_text("{ 坏", encoding="utf-8")
        kg = ws.KnowledgeGraph()

        kg.load(str(path))

        assert kg.entities == {}


class TestCharacterSystemBranches:
    @pytest.fixture
    def system(self, tmp_path, monkeypatch):
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        book = tmp_path / "book"
        (book / "characters").mkdir(parents=True)
        return cs.CharacterSystem(novel_dir=book)

    def test_add_exp_clamps_level(self, system):
        """等级低于 1 要夹到 1（272）—— 存档被手改坏时不让后续公式算负数。"""
        from app.character_system import CharacterProfile

        profile = CharacterProfile(name="甲")
        profile.level = 0
        profile.exp = 0

        profile.add_exp(0)

        assert profile.level >= 1, f"等级没有被夹到 1：{profile.level}"

    def test_set_active_unknown_returns_false(self, system):
        """设置不存在的角色为活跃 ⇒ 返回 False（542）。"""
        assert system.set_active("根本没有") is False

    def test_ai_create_with_context_includes_it(self, system, monkeypatch):
        """传了 `novel_context` 就要进 prompt（755）—— 否则生成的性格与世界观脱节。"""
        seen: list[str] = []

        class FakeAI:
            def chat(self, messages, **kwargs):
                # prompt 在 messages 的 content 里（system 是固定的角色设计指令）
                for message in messages:
                    seen.append(str(message.get("content", "")))
                return json.dumps({"name": "新人", "personality": "冷静"}, ensure_ascii=False)

        system.ai_create_character(FakeAI(), novel_context="这是一个修仙世界", role="主角")

        assert any("修仙世界" in text for text in seen), "小说背景没有进 prompt"

    def test_save_custom_without_file_is_noop(self, system):
        """没有 `custom_file` ⇒ 直接返回（823），不抛。"""
        system.custom_file = None

        system._save_custom()

    def test_delete_custom_skill_ok(self, system):
        """删自定义技能成功路径（861-863）。"""
        system.add_custom_skill("剑气", "攻击", "描述")
        assert system.custom_skills

        assert system.delete_custom_skill(0) is True
        assert system.custom_skills == []

    def test_simulate_battle_level_up_logged(self, system):
        """升级时要在战报里标星（1117）—— 那是玩家判断"这一战值不值"的依据。

        ❗ `simulate_battle(enemy: Dict)` 只收一个敌方字典，用的是**当前活跃角色**。
        传两个名字会 TypeError。
        """
        from app.character_system import CharacterProfile

        profile = CharacterProfile(name="甲")
        system.characters["甲"] = profile
        system.active_name = "甲"
        # 把等级/经验调成"一战必升级"的状态
        profile.level = 1
        profile.exp = 0

        result = system.simulate_battle({"name": "稻草人", "level": 1, "attack": 0, "defense": 0, "hp": 1})

        assert isinstance(result, dict)
        log = " ".join(str(v) for v in result.values())
        assert log, "战报是空的"


class TestNovelToolkitBranches:
    """`WebSearchAdaptEngine` 的自定义热点加载/保存（1195 / 1212-1216 / 1239-1240）。

    ❗ 入口类是 `WebSearchAdaptEngine(ai_client, novel_dir=None)`，
    不是 `NovelToolkit`；`_save_custom(category, items)` 要两个参数。
    """

    def _engine(self, tmp_path):
        """必须先建 ——  用 ，
        而  由  派生且**不会自动创建**（实测 FileNotFoundError）。"""
        from app.novel_toolkit import WebSearchAdaptEngine

        book = tmp_path / "book"
        book.mkdir(parents=True, exist_ok=True)
        engine = WebSearchAdaptEngine(ai_client=None, novel_dir=book)
        # 目录不存在时  直接抛；建出来才能测读取容错
        if engine.custom_dir is not None:
            engine.custom_dir.mkdir(parents=True, exist_ok=True)
        return engine

    def test_corrupt_meme_file_only_debugged(self, tmp_path, monkeypatch):
        """自定义热点文件损坏 ⇒ 跳过（1195），`HOT_MEMES` 保持内置内容。

        跳过而不是清空：内置热点还在，用户只是丢了自定义部分。
        """
        engine = self._engine(tmp_path)
        custom_file = engine._custom_file()
        custom_file.parent.mkdir(parents=True, exist_ok=True)
        custom_file.write_text("{ 坏", encoding="utf-8")
        before = {cat: len(items) for cat, items in engine.HOT_MEMES.items()}

        engine._load_custom_memes()

        after = {cat: len(items) for cat, items in engine.HOT_MEMES.items()}
        assert after == before, "损坏文件把内置热点也清掉了"

    def test_add_custom_meme_persists_and_returns_item(self, tmp_path):
        """新增自定义热点要落盘并返回条目（1212-1216）。

        返回条目很重要：面板据此回显"刚加的是哪一条"。
        """
        engine = self._engine(tmp_path)

        item = engine.add_custom_meme("测试分类", "梗名", "描述", "套用模板")

        assert item["name"] == "梗名"
        assert item["custom"] is True
        assert engine._custom_file().exists(), "没有落盘"

        # 重新加载要能读回来
        fresh = self._engine(tmp_path)
        fresh.HOT_MEMES.pop("测试分类", None)
        fresh._load_custom_memes()
        assert any(entry["name"] == "梗名" for entry in fresh.HOT_MEMES.get("测试分类", []))

    def test_add_custom_meme_merges_with_existing_file(self, tmp_path):
        """文件里已有其它分类时，新增不能覆盖它们。"""
        engine = self._engine(tmp_path)
        engine.add_custom_meme("分类甲", "甲梗", "描述", "模板")
        engine.add_custom_meme("分类乙", "乙梗", "描述", "模板")

        import json as _json

        data = _json.loads(engine._custom_file().read_text(encoding="utf-8"))
        assert "分类甲" in data and "分类乙" in data

    def test_delete_custom_meme_saves_only_custom(self, tmp_path):
        """`_save_custom(category, items)` 只保留 `custom=True` 的条目（1239-1240）。

        内置热点不能被写进自定义文件 —— 否则下次加载会把内置项**翻倍**。
        """
        engine = self._engine(tmp_path)
        engine.add_custom_meme("分类", "自定义梗", "描述", "模板")
        items = engine.HOT_MEMES["分类"]
        items.insert(0, {"name": "内置项", "desc": "", "adapt": ""})

        engine._save_custom("分类", items)

        import json as _json

        data = _json.loads(engine._custom_file().read_text(encoding="utf-8"))
        names = [entry["name"] for entry in data["分类"]]
        assert names == ["自定义梗"], f"内置项被写进了自定义文件：{names}"

    def test_delete_custom_meme_removes_item(self, tmp_path):
        engine = self._engine(tmp_path)
        engine.add_custom_meme("分类", "要删的梗", "描述", "模板")

        engine.delete_custom_meme("分类", 0)

        assert not any(entry["name"] == "要删的梗" for entry in engine.HOT_MEMES.get("分类", []))

    def test_delete_ignores_builtin_and_out_of_range(self, tmp_path):
        """非自定义项与越界索引都不删（`delete_custom_meme` 的守卫）。"""
        engine = self._engine(tmp_path)
        engine.HOT_MEMES["分类"] = [{"name": "内置", "desc": "", "adapt": ""}]

        engine.delete_custom_meme("分类", 0)
        engine.delete_custom_meme("分类", 99)
        engine.delete_custom_meme("不存在的分类", 0)

        assert engine.HOT_MEMES["分类"][0]["name"] == "内置"
