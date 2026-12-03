"""收尾补测 A：解析 / 记忆 / 图像 / AI 客户端 / 弹窗 / 主题 / 密钥 / 回炉 / 元素库 / 存储 / 血脉 / 事件总线。

这里的每一条都对应一行此前**从未被执行**的代码，而且都是"用户能不能看到
问题"的那类分支：解析降级、索引保护、探测结果、未配置地址、密钥轮换、
归档版本过滤、损坏文件归一化。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

# --------------------------------------------------------------------- parsing


class TestExtractCompleteObjectsBadInner:
    """配平但非法的子对象要被跳过，不能让整批提取崩掉（`parsing` 321-322）。

    真实触发场景：AI 手写 `"张三": {"a" 1}`（缺冒号）。以前这里直接
    `json.loads` 抛出去，`parse_characters_payload` 整批失败 —— 一个字的错
    让整章角色都丢。
    """

    def test_balanced_but_invalid_inner_object_is_skipped(self):
        from app.parsing import _extract_complete_objects

        result = _extract_complete_objects('"甲": {"a" 1}')

        assert result == {}, f"坏子对象没有被跳过：{result}"

    def test_good_and_bad_mixed_keeps_good(self):
        """同一段里好坏混杂 ⇒ 好的留下、坏的跳过（这才是"容错"的实际语义）。"""
        from app.parsing import _extract_complete_objects

        text = '"甲": {"a" 1}, "乙": {"age": 20}'

        result = _extract_complete_objects(text)

        assert result.get("乙") == {"age": 20}
        assert "甲" not in result


class TestParseExpJsonFenceStripping:
    """`parse_exp_json` 的 Strategy 2：先剥 ```json / ``` 前缀，再剥尾部围栏。

    这几行只在 **Strategy 1 失败**时执行（Strategy 1 是括号深度追踪 + 去尾逗号）。
    所以样本必须是"围栏包着、且 JSON 本身不完整"的响应 —— 这正是 AI 被
    token 上限截断时最常见的形状。
    """

    def test_json_fence_prefix_stripped(self):
        from app.parsing import parse_exp_json

        text = '```json\n{"甲": {"action": "a", "exp": 1}\n```'

        result = parse_exp_json(text)

        assert result["甲"]["exp"] == 1, f"带 ```json 围栏的截断响应没救回来：{result}"

    def test_plain_fence_prefix_stripped(self):
        """`elif cleaned.startswith("```")` 分支 —— 围栏没写语言标记。"""
        from app.parsing import parse_exp_json

        text = '```\n{"甲": {"action": "b", "exp": 2}\n```'

        result = parse_exp_json(text)

        assert result["甲"]["exp"] == 2

    def test_trailing_fence_only(self):
        """只有尾部围栏（前半截被上游截掉了），同样要能剥。"""
        from app.parsing import parse_exp_json

        text = '{"甲": {"action": "c", "exp": 3}\n```'

        result = parse_exp_json(text)

        assert result["甲"]["exp"] == 3


# --------------------------------------------------------------- memory_manager


@pytest.fixture
def manager(tmp_path):
    from app.memory_manager import MemoryManager

    book = tmp_path / "book"
    book.mkdir()
    (book / "memory").mkdir()
    return MemoryManager(book)


class TestInvertedIndexGuardOnStatError:
    """🔴 `stat()` 失败时**必须**拒绝写入，不能继续用空索引覆盖（`memory_manager` 271-273）。

    旧实现：`except OSError: logger.debug(...)` 然后往下走 —— 明明是为了
    "别用空索引覆盖已有索引"才加的守卫，却被异常路径整个绕过。
    触发条件很现实：杀毒软件锁住索引文件、只读挂载、Windows 长路径。
    """

    def test_stat_failure_refuses_to_overwrite(self, manager, monkeypatch):
        manager._inverted_index = {}
        manager._inverted_index_load_failed = False
        original = '{"词": ["doc-1"]}'
        manager.inverted_index_file.write_text(original, encoding="utf-8")

        real_stat = Path.stat

        def boom(self, *args, **kwargs):
            if self.name == manager.inverted_index_file.name:
                raise OSError("stat 被拒（模拟杀毒锁文件）")
            return real_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", boom)

        manager._save_inverted_index()

        assert manager.inverted_index_file.read_text(encoding="utf-8") == original, (
            "stat 失败后仍然把索引覆盖成了空 —— 守卫被异常路径绕过"
        )

    def test_stat_ok_still_overwrites_when_no_existing_index(self, manager):
        """对照组：没有既有索引时照常写，守卫不能把正常路径也拦掉。"""
        manager._inverted_index = {}
        manager._inverted_index_load_failed = False
        assert not manager.inverted_index_file.exists()

        manager._save_inverted_index()

        assert manager.inverted_index_file.exists()


class TestAnnotateEventNonListPage:
    """分页内容是合法 JSON 但不是数组 ⇒ 拒绝标注并返回 False（`memory_manager` 887-888）。

    为什么不是"跳过这一条"：分页结构被写坏意味着整页都不可信，
    硬改会把坏结构写回去。返回 False 让面板提示"这页需要重建"。
    """

    def test_dict_page_returns_false(self, manager):
        page = manager._get_timeline_page(1)
        page_file = manager.timeline_dir / f"timeline_{page:03d}.json"
        page_file.parent.mkdir(parents=True, exist_ok=True)
        page_file.write_text(json.dumps({"events": []}), encoding="utf-8")

        assert manager.annotate_event(1, "某事件", location="山门") is False
        assert json.loads(page_file.read_text(encoding="utf-8")) == {"events": []}, "坏分页被改写了"

    def test_list_page_still_annotates(self, manager):
        """对照组：正常分页能标注成功。"""
        manager.add_event(1, "入门", "story")

        assert manager.annotate_event(1, "入门", location="山门") is True


class TestCacheCapacityBound:
    """关键词缓存超过上限要整体清空（`memory_manager` 1273）。

    不清的话是**无界增长**：每分析一段不同文本就多一个键，
    整本书跑完缓存里躺着几千段全文（每段最多 4000 字）。
    """

    def test_cache_cleared_when_full(self, monkeypatch):
        from app.memory_manager import MemoryManager

        monkeypatch.setattr(MemoryManager, "_KW_CACHE_MAX", 1)
        MemoryManager._KW_CACHE.clear()

        MemoryManager._extract_keywords("第一段文本，带一些词")
        MemoryManager._extract_keywords("第二段完全不同的文本")

        assert len(MemoryManager._KW_CACHE) == 1, "缓存满了没有清空（无界增长）"


# --------------------------------------------------------------- image_generator


class TestCheckBackendModelsParserFails:
    """健康接口兼做模型列表时，解析失败只丢模型列表、不影响"后端可用"（`image_generator` 320-321）。

    SD WebUI 就是这种后端：`/sdapi/v1/sd-models` 同时充当健康探测。
    如果解析失败让整次探测失败，用户会以为"后端连不上"，
    实际上只是模型清单的 JSON 长得不一样（换了版本/套了代理）。
    """

    def test_value_error_from_json_keeps_backend_ok(self, monkeypatch):
        from app import image_generator as ig

        class _Cfg:
            def __init__(self, values):
                self._v = values

            def get(self, key, default=None):
                return self._v.get(key, default)

        gen = ig.ImageGenerator(_Cfg({"img_provider": "sdapi", "img_api_base": "http://127.0.0.1:7860"}))

        class _Resp:
            status_code = 200

            def json(self):
                raise ValueError("响应不是 JSON")

        monkeypatch.setattr(ig.httpx, "get", lambda *a, **kw: _Resp())

        result = gen.check_backend()

        assert result.ok is True, f"解析模型列表失败把整次探测判成不可用了：{result.message}"
        assert "可用" in result.message


# --------------------------------------------------------------------- ai_client


class TestRecordUsageWithoutMaterial:
    """连估算材料都没有时**不记账**，只观察调用（`ai_client` 1358-1359）。

    "没数据"和"用了 0 个 token"是两件事。前者不记，后者会虚增调用次数，
    让用量面板出现一批 0 token 的空记录，把平均值算歪。
    """

    def test_none_usage_with_empty_material_only_observes(self):
        from app import ai_client as ac

        class _Cfg:
            def get(self, key, default=None):
                return default

        client = ac.AIClient(_Cfg())
        calls = []
        client._observe_call = lambda provider, model, latency_ms, ok: calls.append((provider, model, ok))

        client._record_usage(None, "p", "m")  # 无 usage、无 messages、无输出

        assert calls == [("p", "m", True)], f"没有走「只观察不记账」的分支：{calls}"


class TestChatStreamEmptyBase:
    """`api_base` 为空且后端没有默认地址 ⇒ 抛出可读错误（`ai_client` 1434）。

    这条错误文案是**用户唯一的线索**：只说 "AI API未配置" 会让人反复去查
    API Key，而真正缺的是地址。
    """

    def test_empty_base_raises_with_provider_name(self):
        from app import ai_client as ac

        class _Cfg:
            def get(self, key, default=None):
                return {"api_provider": "custom", "api_key": "sk-test", "api_base": "", "model": "m"}.get(key, default)

        client = ac.AIClient(_Cfg())

        with pytest.raises(Exception, match="未配置 API 地址"):
            client.chat_stream([{"role": "user", "content": "hi"}])


# ----------------------------------------------------------------------- dialogs


class TestMessageboxLazyImport:
    """`_messagebox()` 延迟导入（`dialogs` 638-640）。

    这条延迟导入是"本模块能在无 Tk 环境被导入"的承诺的一部分 ——
    如果有人在文件顶部写 `from tkinter import messagebox`，
    CI（无显示）会在 import 阶段直接失败。
    """

    def test_imports_only_on_demand(self):
        from app import dialogs

        box = dialogs._messagebox()

        assert box.__name__ == "tkinter.messagebox"


# ------------------------------------------------------------------- theme_switch


class TestThemeSwapEdgeCases:
    def test_canvas_itemcget_error_skipped(self):
        """单个画布元素读不出颜色 ⇒ 跳过它、继续换别的（`theme_switch` 107-108）。

        画布上可能有已被删除但仍在 `find_all()` 里的元素（Tk 的 item id 复用）。
        让整个重上色中断，会让界面停在"一半新色一半旧色"。
        """
        from app import theme_switch as ts

        class _Canvas:
            def find_all(self):
                return [1]

            def itemcget(self, *_a):
                raise ts.tk.TclError("item 已被删除")

        assert ts._swap_canvas_items(_Canvas(), {"#ffffff": "#000000"}) == 0

    def test_style_sheet_owned_widget_skipped(self):
        """ttk 控件不逐控件改色（`theme_switch` 151）——它的颜色由样式表驱动。

        如果这里也走 `_swap_option`，会与 `apply_theme` 抢同一个控件：
        样式表说 A、控件属性说 B，切主题后颜色会随机不动。
        """
        from app import theme_switch as ts

        class _FakeTtk(ts.ttk.Widget):
            def winfo_children(self):
                return []

        widget = object.__new__(_FakeTtk)

        touched = ts.retheme_widgets(widget, {"#111111": "#222222"}, {"#111111": "#333333"})

        assert touched == 0


# ------------------------------------------------------------------ secure_config


@pytest.fixture
def config_dir(tmp_path):
    """`SecureConfig` 的密钥目录（独立于 home，避免碰到真实密钥）。"""
    path = tmp_path / "secure"
    path.mkdir()
    return path


@pytest.fixture
def secure(config_dir):
    from app.secure_config import SecureConfig

    return SecureConfig(config_dir=config_dir)


class TestRotateKeyBackup:
    def test_existing_backup_replaced(self, secure, monkeypatch):
        """轮换时同名备份已存在 ⇒ 先删掉再改名（`secure_config` 196）。

        不删的话 `rename` 在 Windows 上直接抛 FileExistsError，
        整个轮换失败 —— 而轮换正是"密钥泄露后唯一的补救手段"。
        """
        from app import secure_config as sc

        secure.set_ai_key("default", "sk-old")
        frozen = "20260101_000000"
        monkeypatch.setattr(sc.time, "strftime", lambda *_a: frozen)
        backup = secure.key_file.with_name(f"{secure.key_file.name}.old-{frozen}")
        backup.write_bytes(b"stale")

        secure._rotate_key(RuntimeError("旧密钥解不开"))

        assert backup.read_bytes() != b"stale", "同名备份没有被更新"
        assert secure.key_file.exists(), "轮换后没有生成新密钥文件"

    def test_backup_failure_does_not_block_rotation(self, secure, monkeypatch):
        """备份失败只记 warning，继续生成新密钥（`secure_config` 198-199）。

        "备份旧密钥"是**尽力而为**：旧密钥已经不可用了（就是要轮换掉它），
        为它放弃轮换等于让泄露的密钥继续生效。
        """
        secure.set_ai_key("default", "sk-old")

        def boom(self, target):
            raise OSError("目标被占用")

        monkeypatch.setattr(Path, "rename", boom)

        secure._rotate_key(RuntimeError("旧密钥解不开"))

        assert secure.key_file.exists(), "备份失败后没有继续写新密钥"


# ------------------------------------------------------------------------- rework


class TestReworkLabelsAndFilters:
    def test_unknown_status_falls_back_to_code(self):
        """未知状态的标签回落到原始 code，而不是 KeyError（`rework` 187）。

        回炉记录是**跨版本**读的：旧版本写过 `status="paused"`，
        新版本删了这个状态，面板一打开就会崩在 `STATUS_LABELS[...]`。
        """
        from app.rework import ReworkRecord

        record = ReworkRecord(chapter=1, status="legacy_status", reason_code="manual", reason_text="")

        assert record.status_label == "legacy_status"

    def test_unparsable_version_file_skipped(self, tmp_path):
        """归档目录里 `version.txt` 这种"看着像版本但不是"的文件要跳过（`rework` 408）。"""
        from app.rework import ARCHIVE_DIR, REWORK_DIR, ReworkStore, archive_folder_name

        store = ReworkStore(tmp_path)
        # ❗ 归档在 `<novel>/rework/archive/<章目录>`（`base_dir` 已带 REWORK_DIR）
        folder = tmp_path / REWORK_DIR / ARCHIVE_DIR / archive_folder_name(3)
        folder.mkdir(parents=True)
        (folder / "version.txt").write_text("不是版本文件", encoding="utf-8")
        (folder / "v1.txt").write_text("正文", encoding="utf-8")

        rows = store.list_versions(3)

        assert [r["version"] for r in rows] == [1], f"把非版本文件也列进去了：{rows}"

    def test_non_chapter_filename_skipped(self, tmp_path):
        """`chapter_abc.txt` 没有章号 ⇒ 跳过（`rework` 568），不能让整次扫描崩。

        `int("abc")` 会抛 ValueError；以前它会让"扫描可回炉章节"整页空白。
        """
        from app.rework import scan

        chapters = tmp_path / "chapters"
        chapters.mkdir()
        (chapters / "chapter_abc.txt").write_text("字" * 2000, encoding="utf-8")
        (chapters / "chapter_0001.txt").write_text("字" * 2000, encoding="utf-8")

        rows = scan(tmp_path, min_hanzi=100)

        assert [r["chapter"] for r in rows] == [1], f"文件名没有章号时没跳过：{rows}"


# ------------------------------------------------------------------ novel_toolkit


class TestElementLibraryCandidates:
    def test_corrupt_candidate_continues(self, tmp_path, monkeypatch):
        """候选文件 JSON 坏了 ⇒ 继续试下一个，而不是抛给调用方（`novel_toolkit` 66-67）。

        元素库是**可选的随包数据**：它坏了应该退化成内置默认值，
        而不是让"打开工具面板"这一步直接失败。
        """
        from app import novel_toolkit as nt

        app_dir = tmp_path / "app"
        app_dir.mkdir()
        monkeypatch.setattr(nt, "__file__", str(app_dir / "novel_toolkit.py"))
        monkeypatch.chdir(tmp_path)  # 让"当前工作目录"候选也不命中

        data_dir = tmp_path / "userdata"
        data_dir.mkdir()
        (data_dir / "elements.json").write_text("{ 这不是 JSON", encoding="utf-8")
        monkeypatch.setenv("AI_NOVEL_DATA_DIR", str(data_dir))

        # ❗ 是 `ElementLibrary` 的方法（不是模块级函数）：`__init__` 里就会调一次，
        # 所以要先建实例（novel_dir=None 不建自定义目录）再显式调。
        assert nt.ElementLibrary(None)._load_categories_from_json() is None

    def test_valid_candidate_loaded(self, tmp_path, monkeypatch):
        """对照组：候选可用时正常返回内容。"""
        from app import novel_toolkit as nt

        app_dir = tmp_path / "app"
        app_dir.mkdir()
        monkeypatch.setattr(nt, "__file__", str(app_dir / "novel_toolkit.py"))
        monkeypatch.chdir(tmp_path)

        data_dir = tmp_path / "userdata"
        data_dir.mkdir()
        (data_dir / "elements.json").write_text(json.dumps({"分类": ["元素"]}), encoding="utf-8")
        monkeypatch.setenv("AI_NOVEL_DATA_DIR", str(data_dir))

        assert nt.ElementLibrary(None)._load_categories_from_json() == {"分类": ["元素"]}


# ------------------------------------------------------------------- novel_store


class TestNovelStoreNormalization:
    def test_meta_not_dict_normalized(self, tmp_path):
        """`meta.json` 是合法 JSON 但不是对象 ⇒ 归一化成 `{}`（`novel_store` 101）。"""
        from app.novel_store import NovelStore

        store = NovelStore(tmp_path)
        store.meta_path.write_text("[]", encoding="utf-8")

        assert store.read_meta() == {}

    def test_corrupt_outline_raises_when_asked(self, tmp_path):
        """损坏 + `raise_on_corrupt=True` ⇒ 抛 `NovelDataError`（`novel_store` 142）。"""
        from app.novel_store import NovelDataError, NovelStore

        store = NovelStore(tmp_path)
        store.outline_path.write_text("{ 坏掉的大纲", encoding="utf-8")

        with pytest.raises(NovelDataError):
            store.read_outline(raise_on_corrupt=True)

    def test_append_outline_rejects_non_list(self, tmp_path):
        """`append_outline` 传非 list 要明确报 TypeError（`novel_store` 158）。

        不拦的话 `outline.extend("abc")` 会把字符串拆成三个字符写进大纲。
        """
        from app.novel_store import NovelStore

        store = NovelStore(tmp_path)

        with pytest.raises(TypeError, match="chapters"):
            store.append_outline("不是列表")


# ----------------------------------------------------------------------- lineage


class TestBuildLineageInherited:
    def test_inherited_dimensions_merged(self, tmp_path):
        """显式传入的继承维度要覆盖默认值（`lineage` 232-234）。

        这是"续集继承哪些设定"的唯一入口：漏掉合并，用户勾选的继承项
        会在子代里全部回到默认值，且没有任何报错。
        """
        from app.lineage import INHERIT_DIMENSIONS, build_lineage_record

        key = INHERIT_DIMENSIONS[0]
        record = build_lineage_record(tmp_path, generation=2, era_gap_years=10, inherited={key: True})

        assert record.inherited[key] is True

    def test_defaults_applied_without_inherited(self, tmp_path):
        from app.lineage import build_lineage_record

        assert build_lineage_record(tmp_path, generation=2).inherited is not None


# -------------------------------------------------------------------- events/bus


class TestBusUnsubscribeEdges:
    def test_removing_absent_handler_returns_false(self):
        """桶里还有别的处理器、但要移除的那个不在 ⇒ False（`events` 148-149）。

        不能用 `bucket.remove()` 直接抛 ValueError：取消订阅是**幂等**操作，
        面板关闭时会对同一处理器取消两次。
        """
        from app.events.bus import EventBus

        bus = EventBus()
        bus.subscribe("topic", lambda **_kw: None)

        assert bus.unsubscribe("topic", lambda **_kw: None) is False

    def test_unsubscribe_all_single_topic(self):
        """`unsubscribe_all(topic)` 只清这一个主题并返回条数（`events` 161）。"""
        from app.events.bus import EventBus

        bus = EventBus()
        for _ in range(3):
            bus.subscribe("a", lambda **_kw: None)
        bus.subscribe("b", lambda **_kw: None)

        assert bus.unsubscribe_all("a") == 3
        assert bus.subscriber_count("b") == 1, "只清 a 却把 b 也清了"
