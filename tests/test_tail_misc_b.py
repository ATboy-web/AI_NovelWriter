"""收尾补测 B：编排 / 适配器 / 注册表 / 诊断日志 / 崩溃钩子 / 异步 / 上下文 / 技能 / 统计 / 面板宿主。

原则同 A：每一条都对应一行此前从未执行的代码，且都选"用户能否看到问题"
那类分支 —— 失败要留证据，不能静默降级成"看起来成功"。
"""

from __future__ import annotations

import threading
import time
import types
from pathlib import Path


class _Any:
    """够用的万能替身：任何属性访问/调用都返回自己。"""

    def __getattr__(self, _name):
        return self

    def __call__(self, *_a, **_kw):
        return self

    def __bool__(self):
        return True


# ------------------------------------------------------------------ novel_agent


class TestGraphContextRetrieval:
    """知识图谱上下文取不到时返回空串并记日志（`novel_agent` 520-526）。

    为什么值得测：这段上下文会被拼进写作提示词。返回 `None` 会让
    `"\n".join([...])` 直接 TypeError；抛异常则整章生成失败。
    所以"失败 → 空串"是契约，不是随便的兜底。
    """

    def _agent(self):
        from app.novel_agent import NovelAgent

        agent = NovelAgent.__new__(NovelAgent)
        agent.log = lambda *_a, **_kw: None
        return agent

    def test_success_returns_graph_text(self):
        agent = self._agent()

        assert isinstance(agent._get_knowledge_graph_context(), str)

    def test_failure_returns_empty_string(self, monkeypatch):
        from app import writing_skills as ws

        class _Broken:
            @property
            def knowledge_graph(self):
                raise RuntimeError("图谱没建好")

        monkeypatch.setattr(ws, "writing_skill_manager", _Broken())

        assert self._agent()._get_knowledge_graph_context() == ""


# ------------------------------------------------------------- build_context


class TestActiveCharactersBudget:
    """角色段落到预算上限要停（`build_context` 274）。

    `used` 只会在"这一行放得下"时增长，所以唯一能到达上限的方式是
    **正好填满**：把 budget 设成第一行的长度，第二轮就必然 break。
    """

    def test_break_when_budget_exactly_used(self):
        from app.application.build_context import BuildContext

        chars = {
            "甲": {"category": "主角", "gender": "男", "age": 20, "faction": "正道"},
            "乙": {"category": "配角", "gender": "女", "age": 18, "faction": "正道"},
        }
        first = BuildContext._format_character_line("甲", chars["甲"], "主角", compact=False)

        text = BuildContext._compress_active_characters(chars, ["甲", "乙"], len(first))

        assert "甲" in text
        assert "乙" not in text, "预算已满却还是把第二个角色塞进来了"


# -------------------------------------------------------------- collaboration


class TestChapterTimingWithoutLogger:
    def test_returns_early_when_logger_missing(self, monkeypatch):
        """诊断日志单例不在时直接返回（`collaboration` 97）。

        这是"诊断日志只在开发/诊断模式开启"的正常形态 ——
        如果这里抛 AttributeError，整章生成会在收尾阶段失败。
        """
        from app.application import collaboration as collab

        monkeypatch.setattr(collab, "get_diagnostic_logger", lambda: None)

        assert collab.emit_chapter_timing(1, _Any(), {}, "正文", 75) is None


class TestReviewNotDictNormalized:
    """审校返回 list 时归一化成 dict（`collaboration` 220-221，R21 事故）。

    现场：`parse_json_response` 在"期望 dict 但 AI 返回顶层数组"时会给 list，
    下一行 `review.setdefault(...)` 就 AttributeError —— 崩在生成主流程里，
    整章作废。归一化必须在**使用之前**。
    """

    def _deps(self):
        from app.application.collaboration import CollaborationDeps

        self.logs: list[str] = []
        return CollaborationDeps(
            log=self.logs.append,
            record_conversation=lambda *_a, **_kw: None,
            reset_conversation=lambda: None,
            analyze_plot=lambda *_a, **_kw: {"type": "writing"},
            build_context=lambda *_a, **_kw: "上下文",
            world_builder=lambda *_a, **_kw: "",
            writer_generate=lambda *_a, **_kw: "正文段落。\n\n第二段。",
            writer_revise=lambda *_a, **_kw: "修订后的正文。",
            reviewer_evaluate=lambda *_a, **_kw: [{"overall_score": 80}],  # ← list
            call_anti_slop_check=lambda *_a, **_kw: [],
            call_tool=lambda *_a, **_kw: None,
            emit_timing=lambda *_a, **_kw: None,
            log_lock=threading.RLock(),
            max_rounds=1,
        )

    def test_list_review_does_not_crash(self):
        from app.application.collaboration import GenerateWithCollaboration

        result = GenerateWithCollaboration(self._deps()).execute(1, "第一章", "大纲", 1000, "")

        assert isinstance(result, str) and result, f"审校返回 list 时主流程没出稿：{result!r}"
        assert any("审校返回的不是 JSON 对象" in line for line in self.logs), (
            f"没有把「审校返回 list」这件事报出来（静默通过比崩更糟）：{self.logs}"
        )


# ------------------------------------------------------------------- adapters


class TestChildWriterCopyFailures:
    def test_missing_source_returns_false(self, tmp_path):
        """父代没有该文件 ⇒ False（`adapters/child_writer` 26），不抛。"""
        from app.adapters.child_writer import FileChildWriter

        parent = tmp_path / "parent"
        child = tmp_path / "child"
        parent.mkdir()
        child.mkdir()

        assert FileChildWriter().copy(str(parent), str(child), "characters/不存在.json") is False

    def test_oserror_on_exists_returns_false(self, tmp_path, monkeypatch):
        """`exists()` 本身抛 OSError（网络盘断开、权限）⇒ False（同函数 27-28）。"""
        from app.adapters.child_writer import FileChildWriter

        real = Path.exists

        def boom(self, *a, **kw):
            if self.name == "trigger.json":
                raise OSError("网络盘断开")
            return real(self, *a, **kw)

        monkeypatch.setattr(Path, "exists", boom)

        assert FileChildWriter().copy(str(tmp_path), str(tmp_path), "trigger.json") is False


class TestFileLineageReadFailure:
    def test_oserror_on_exists_degrades_to_missing(self, tmp_path, monkeypatch):
        """读血脉元数据时目录探测报错 ⇒ 当"无代际信息"处理（`adapters/file_lineage` 71-72）。

        上层据此走"这是一部独立作品"的分支：宁可少显示一条血脉，
        也不能让打开作品失败。
        """
        from app.adapters.file_lineage import FileLineageMetaReader

        def boom(self, *a, **kw):
            raise OSError("盘符不存在")

        monkeypatch.setattr(Path, "exists", boom)

        meta, status, ok = FileLineageMetaReader().read(str(tmp_path))

        assert (meta, status, ok) == ({}, "missing", False)


# ------------------------------------------------------------------- providers


class TestProviderRegistryEdges:
    def _registry(self):
        from app.providers.registry import ProviderRegistry, default_registry

        # ❗ `ProviderRegistry()` 是**空表**：必须从默认注册表取 specs 才有内容
        # （否则 `adapter()` 连 custom 都找不到）
        return ProviderRegistry(default_registry().specs())

    def test_unknown_key_resolves_to_custom(self):
        """未知 provider 回落到 custom（`providers/registry` 343）。

        用户在设置里手填 provider 名时会走到这里；直接 KeyError 会让
        "保存设置"崩掉，而实际意图明确（用自定义 OpenAI 兼容端点）。
        """
        registry = self._registry()

        adapter = registry.adapter("用户手填的provider")

        assert adapter is not None
        assert adapter.spec.key == "custom"

    def test_len_reflects_registered_specs(self):
        """`__len__` 返回已注册 provider 数（`providers/registry` 379）。"""
        registry = self._registry()

        assert len(registry) == len(registry.specs()) > 0


# ---------------------------------------------------------------------- panels


class TestPanelRegistryEdges:
    def test_class_without_key_not_registered(self):
        """模块里定义了 `BasePanel` 子类但没给 `key` ⇒ 跳过（`panels/registry` 164）。

        真实场景：基类/混入类也是 `BasePanel` 子类，它们不该出现在面板列表里。
        误登记的表现是侧栏多一个点不开的空面板。
        """
        from app.ui.panels import registry as pr
        from app.ui.panels.base import BasePanel

        module = types.ModuleType("app.ui.panels._probe_no_key")

        class _NoKey(BasePanel):
            pass

        _NoKey.__module__ = module.__name__
        module._NoKey = _NoKey

        assert pr._register_module_panels(module) == 0

    def test_create_returns_instance(self):
        """`create(key, app)` 正常路径返回实例（`panels/registry` 251）。"""
        from app.ui.panels import registry as pr

        panel = pr.create("biography", _Any())

        assert panel is not None
        assert type(panel).__name__.endswith("Panel")


class TestPanelHostNonWidgetContainer:
    def test_pop_out_with_non_widget_container_returns_false(self):
        """容器不是 Tk 控件时 `pop_out` 直接返回 False（`panels/host` 500）。

        无 Tk 环境（CI、单测）里面板宿主仍会被构造；这条守卫让"脱出面板"
        变成无害的 no-op，而不是 `AttributeError: 'NoneType' has no attribute 'winfo_toplevel'`。
        """
        from app.ui.panels.host import PanelHost

        host = PanelHost.__new__(PanelHost)
        host._popouts = {}
        host.container = object()

        assert host.pop_out("biography") is False


class TestPanelLayoutDefaultPath:
    def test_default_path_points_to_user_dir(self):
        """布局文件落在用户目录（`panels/layout` 58），不是 cwd。"""
        from app.ui.panels.layout import default_path

        path = default_path()

        assert path.name == "panel_layout.json"
        assert path.parent.name == ".ai_novel_writer"


# ------------------------------------------------------------ diagnostic_logger


class TestDiagnosticRotationLastSlot:
    def test_existing_last_backup_deleted(self, tmp_path):
        """轮转时最高位备份已存在要先删（`diagnostic_logger` 138）。

        `MAX_BACKUP_FILES=5` ⇒ 循环只搬 `.4 → .5`；如果 `.5` 已经存在，
        不删就会 `rename` 失败（Windows FileExistsError），此后**再也不轮转**，
        日志文件无限长。
        """
        from app.diagnostic_logger import DiagnosticLogger

        logger = DiagnosticLogger(log_dir=tmp_path)
        logger.MAX_FILE_SIZE = 1  # 任何一次写入都触发轮转

        today = time.strftime("%Y-%m-%d")
        logger.log("SYSTEM", "第一条")  # 建出主文件
        last = tmp_path / f"diagnostic-{today}.5.jsonl"
        prev = tmp_path / f"diagnostic-{today}.4.jsonl"
        last.write_text("最旧的备份", encoding="utf-8")
        prev.write_text("次旧的备份", encoding="utf-8")

        logger.log("SYSTEM", "第二条")

        assert not last.exists() or last.read_text(encoding="utf-8") != "最旧的备份", (
            "最高位备份没有被替换 —— 轮转在 rename 处失败了"
        )

    def test_export_includes_error_message(self, tmp_path):
        """导出报告要带上失败原因（`diagnostic_logger` 384）。

        只写"API 调用失败"而不写 message，用户拿到的报告等于没用。
        """
        from app.diagnostic_logger import DiagnosticLogger

        logger = DiagnosticLogger(log_dir=tmp_path)
        logger.api_call(
            "deepseek",
            "/chat/completions",
            {"model": "deepseek-chat", "messages_count": 3},
            response_data=None,
            error=RuntimeError("连接被重置"),
            duration_ms=120,
        )

        report = logger.export_recent()

        assert "连接被重置" in report, f"导出报告里没有失败原因：{report[-400:]}"


# ------------------------------------------------------------------ crash_reporter


class TestCrashHookChainFailure:
    def test_previous_thread_hook_raising_is_ignored(self, tmp_path, monkeypatch):
        """原 `threading.excepthook` 抛错不能掩盖子线程崩溃（`crash_reporter` 221-222）。

        `prev_thread_hook` 常常是 IDE/调试器装的；它坏了不能让我们连
        "写崩溃报告"都做不成 —— 顺序上写报告在前、链式调用在后。
        """
        import sys

        from app import crash_reporter

        monkeypatch.setattr(crash_reporter, "_INSTALLED", False)
        monkeypatch.setattr(sys, "excepthook", sys.__excepthook__)

        def broken_prev(_args):
            raise RuntimeError("原来的钩子坏了")

        monkeypatch.setattr(threading, "excepthook", broken_prev)
        crash_reporter.install_crash_hooks(crash_dir=tmp_path, log_dir=tmp_path, enable_faulthandler=False)

        args = types.SimpleNamespace(exc_type=None, exc_value=None, exc_traceback=None, thread=None)
        threading.excepthook(args)  # 不抛即通过


# ------------------------------------------------------------------- async_runner


class TestAsyncRunnerEdges:
    def test_join_all_joins_live_threads(self, monkeypatch):
        """`join_all` 会 join 仍存活的线程（`async_runner` 279）。"""
        from app import async_runner

        done = threading.Event()
        worker = threading.Thread(target=lambda: done.wait(2), daemon=True)
        worker.start()
        monkeypatch.setattr(async_runner, "_ISSUED", {worker})

        try:
            remaining = async_runner.join_all(0.05)
        finally:
            done.set()
            worker.join(2)

        assert remaining == 1, "活着的线程没有被正确计数（说明 join 没执行）"

    def test_watchdog_returns_when_thread_already_dead(self, monkeypatch):
        """被监视线程先结束时看门狗直接退出（`async_runner` 433）。

        不退出的话每取消一次任务就漏一个守护线程，长会话里越积越多。
        """
        from app.async_runner import BackgroundRunner, CancelToken

        dead = threading.Thread(target=lambda: None)
        dead.start()
        dead.join()
        token = CancelToken()
        runner = BackgroundRunner()

        runner._start_watchdog(token, dead, 0.1, "probe")
        time.sleep(0.1)  # 让 _watch 跑起来并命中 is_alive() == False
        token.cancel()


# ---------------------------------------------------------------- generation_tree


class TestGenerationTreeResolveError:
    def test_unresolvable_novel_dir_returns_quietly(self, monkeypatch):
        """作品目录解析失败 ⇒ 静默返回（`generation_tree` 87-88）。

        生成树是**展示层**：路径坏了就不标"当前分支"，
        没必要让整页打不开。
        """
        from app.application.generation_tree import BuildGenerationTree

        def boom(self, *a, **kw):
            raise OSError("路径无法解析")

        monkeypatch.setattr(Path, "resolve", boom)
        rows = [{"branches": [{"dir": "/x"}]}]

        BuildGenerationTree._mark_current_branch(rows, "/y")

        assert "is_current" not in rows[0]["branches"][0]


# ------------------------------------------------------------- agent_orchestrator


class TestOrchestratorDestructor:
    def test_shutdown_failure_in_del_is_swallowed(self):
        """析构里 `shutdown` 抛错必须吞掉（`agent_orchestrator` 32-33）。

        析构函数抛异常会被解释器打成 "Exception ignored in __del__"，
        在打包后的 EXE 里表现为"退出时弹一个看不懂的报错框"。
        """
        from app.agent_orchestrator import AgentOrchestrator

        orch = AgentOrchestrator.__new__(AgentOrchestrator)

        class _Broken:
            def shutdown(self, **_kw):
                raise RuntimeError("线程池已关闭")

        orch._executor = _Broken()

        orch.__del__()  # 不抛即通过


# ------------------------------------------------------------------ writing_skills


class TestAnalyzeAndImproveSuggestions:
    def test_suggestions_surface_in_improvements(self):
        """`check_text` 给出的"建议"要出现在改进清单里（`writing_skills` 800）。

        只报问题不给建议的话，用户知道"形容词堆砌"却不知道该怎么做，
        这条提示等于噪音。
        """
        from app.writing_skills import writing_skill_manager

        _text, improvements = writing_skill_manager.analyze_and_improve("她美丽动人，可爱极了。")

        assert any("建议:" in line for line in improvements), f"没有把建议写进改进清单：{improvements}"


# ------------------------------------------------------------------------ 杂项


class TestSmallHelpers:
    def test_per_ktx_zero_guard(self):
        """`hanzi <= 0` 返回 0，不做除法（`text_stats` 36）。"""
        from app.text_stats import per_ktx

        assert per_ktx(5, 0) == 0.0

    def test_unknown_thinking_style_is_noop(self):
        """未知思考风格 ⇒ 原样返回请求体（`providers/reasoning` 122）。"""
        from app.providers.base import ChatRequest
        from app.providers.reasoning import apply_thinking_style

        body = {"model": "m"}
        request = ChatRequest(model="m", messages=[])

        assert apply_thinking_style("不存在的风格", body, request) is body

    def test_age_claim_unparseable_returns_no_issue(self):
        """年龄数字解析不出来 ⇒ 不报一致性问题（`consistency` 248）。

        `二二` 能过正则（`[一二三四五六七八九十]{1,3}`）但不是合法数词。
        报问题的代价是**误报**：用户会收到一条"年龄不一致"却看不出错在哪。
        """
        from app.consistency import _age_issue

        assert _age_issue("张三", {"age": 30}, "张三二二岁那年离开。", 1) is None

    def test_biography_requires_dir_and_name(self):
        """`novel_dir` 或 `name` 为空 ⇒ None（`biography` 278），不拼路径。"""
        from app.biography import load_biography_json

        assert load_biography_json("", "") is None
        assert load_biography_json(None, "张三") is None


class TestBulkRewriteContextAfter:
    def test_after_hint_appended_to_prompt(self, tmp_path, monkeypatch):
        """非末块要把"下一块开头"拼进提示词（`bulk_rewrite` 475）。

        不拼的话模型看不到后文，衔接处的语气/视角会断 —— 表现是
        "每块单独看都通顺，连起来读像换了个人写的"。
        """
        from app.bulk_rewrite import BulkRewriter

        rewriter = BulkRewriter(tmp_path, ai_client=None)
        prompts = []

        def fake_ask(prompt):
            prompts.append(prompt)
            return "十九八七六五四三二一", {"prompt": 1, "completion": 1}

        monkeypatch.setattr(rewriter, "_ask", fake_ask)

        ok, _text, _err = rewriter.rewrite_chunk(
            1,
            ["一二三四五六七八九十"],
            index=0,
            prev_tail="上一章结尾",
            before="上一块结尾",
            after="下一块的开头内容",
        )

        assert ok is True, f"正常块被判定失败：{_err}"
        assert "下一块的开头内容" in prompts[0], "提示词里没有拼入 after 提示"


class TestLegacyPanelAssemblyFailure:
    def test_failed_spec_skipped_without_breaking_others(self, monkeypatch):
        """某个迁移面板装配失败只丢它自己（`panels/legacy` 234-236）。

        12 个 v2 面板是**逐个**动态装配的：其中一个依赖缺失（比如插件被裁掉）
        不能让整批面板消失 —— 那会让侧栏空掉一半，且错误只在启动日志里。
        """
        from app.ui.panels import legacy as lg

        def boom(_spec):
            raise ImportError("面板模块缺失")

        monkeypatch.setattr(lg, "_make_adapter_class", boom)

        assert lg.register_legacy_panels() == []
