"""生成主链基线回归（《参考库评审》§6.4 / §6.5）。

## 为什么需要一份"基线"

W1–W10 改到了生成主链的三个模块（`writing_stages.py` / `build_context.py` /
`memory_manager.py`），还新增了伏笔账本、章状态投影、文风体检与综合分。
单测各管一段，没有任何一条用例回答「**整条 5 Agent 链一起跑，产物与成本有没有变**」。

本文件用**固定样例**（固定角色 / 设定 / 时间线 `changes` / 伏笔账本 / 前章摘要）+
**脚本化 AI**（按 system prompt 分派固定回复）把五阶段真跑一遍，把下面三样钉成基线：

- **产物**：正文、评分、综合分（自由模式下为 `None`）；
- **成本**：各阶段 AI 调用次数与提示词总字符数（token 消耗的确定性代理）；
- **接线**：W1 伏笔账本、W4 章状态段确实进了 Writer 上下文；W1 情节伏笔确实入账。

另附**合格稿基线语料**（10 篇中文 + 2 篇英文）：确定性文风体检对已知好稿
不得给出**任何**结论（连 warning 也不该有）—— 阈值不是真理，先证明不误杀；
另留一条反例，确认体检本身没有失效（坏稿仍会被 critical 拦下）。

运行方式与仓库约定一致：无网络、无 Tk、不依赖真实用户目录。

## 为什么隔离技能库文本

风格提示词（`_get_writing_style_prompt`）、评审判据（`writing_presets.review_criteria`）
与去 AI 味检查（`_call_anti_slop_check`）都读**全局技能库**——那随用户目录/同进程
其它测试改变内容。基线要钉的是**生成链本身**的产物与成本，所以这三处固定成短文本；
否则同一次全量测试里前后环境不同，提示词字符数会漂移（实测 5380 → 5900）。
"""

from __future__ import annotations

import json

import pytest

from app.application.chapter_state import state_block, write_cache
from app.application.foreshadow_ledger import ForeshadowLedger
from app.domain.prose import prose_lint
from app.memory_manager import MemoryManager
from app.novel_agent import NovelAgent

# ====================================================================== 固定样例


def _novel_fixture(tmp_path):
    """建一个可重复的"小作品"：角色、设定、章摘要、时间线 changes、伏笔账本。"""
    memory = MemoryManager(tmp_path)
    memory.save_characters(
        {
            "林风": {
                "name": "林风",
                "age": 20,
                "gender": "男",
                "category": "主角",
                "faction": "青岚宗",
                "status": "正常",
            },
            "苏雪": {
                "name": "苏雪",
                "age": 19,
                "gender": "女",
                "category": "配角",
                "faction": "青岚宗",
                "status": "正常",
            },
        }
    )
    memory.save_settings({"世界": {"名称": "青岚界", "地域": {"青岚宗": "东境群山之中"}}})
    memory.set_meta("protagonist", "林风")
    memory.set_meta("genre", "玄幻")
    memory.save_chapter_summary(1, "林风拜入青岚宗，在藏经阁发现一枚青铜钥匙。")

    # W4：时间线事件带结构化 `changes` ⇒ 第 2 章写作时应看到"截至第 1 章的状态"
    timeline_file = tmp_path / "memory" / "timeline" / "timeline_001.json"
    timeline_file.write_text(
        json.dumps(
            [
                {
                    "chapter": 1,
                    "event": "林风在藏经阁发现青铜钥匙",
                    "type": "story",
                    "characters": ["林风"],
                    "changes": [
                        {"subject_id": "林风", "subject_type": "character", "field": "realm", "to": "炼气一层"},
                        {"subject_id": "青铜钥匙", "subject_type": "item", "field": "holder", "to": "林风"},
                    ],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    write_cache(tmp_path)

    # W1：账本里的未回收伏笔应进入 Writer 上下文
    ForeshadowLedger.open(tmp_path).add("青铜钥匙的来历", 1, importance="major", tags=["主线"])
    return memory


OUTLINE = "林风在藏经阁发现青铜钥匙，却被守阁老人拦住。"
WRITER_TEXT = (
    "藏经阁的木门在身后合拢，发出沉闷的一声响。"
    "林风把青铜钥匙握在掌心，钥匙齿上还沾着灰。"
    "“站住。”守阁老人从书架后转出来，“手里拿的什么？”"
    "“一把旧钥匙。”林风摊开手掌，“从第三层书架上掉下来的。”"
    "老人眯起眼睛，拿起钥匙看了很久。"
    "“这不是你能碰的东西。”老人把钥匙收进袖中，“出去吧。”"
)
REVISION_TEXT = WRITER_TEXT + (
    "林风没有立刻离开。他盯着老人的袖口，忽然问：“那把钥匙上为什么刻着我的名字？”"
    "老人背过身去，把灯芯拨亮了一些。"
    "“你明天再来。”老人说，“到时候我告诉你，你父亲当年在阁里拿走了什么。”"
)


def _review_json(score: int, issues=None, suggestions=None) -> str:
    return json.dumps(
        {
            "character_consistency": 90,
            "plot_logic": 88,
            "writing_quality": 89,
            "emotional_impact": 86,
            "pacing": 90,
            "overall_score": score,
            "strengths": ["节奏稳", "对白自然"],
            "issues": issues or [],
            "suggestions": suggestions or [],
            "is_acceptable": True,
        },
        ensure_ascii=False,
    )


class _ScriptedAI:
    """按 system prompt 分派固定回复的 AI 替身，并记录每次调用。

    `NovelAgent.__init__` 会建 `AgentOrchestrator`，后者读 `ai.metrics` /
    `ai.record` —— 所以这里把 `metrics` 指向自身。
    """

    def __init__(self, *, plot, writer, reviewer, reviser=None):
        self.metrics = self
        self._plan = {"plot": plot, "write": writer, "review": reviewer, "revise": reviser or REVISION_TEXT}
        self.calls: list[dict] = []

    def record(self, *_a, **_kw):
        pass

    @staticmethod
    def _phase(system: str) -> str:
        if "正在修订" in system:
            return "revise"
        if "小说审校编辑" in system:
            return "review"
        if "情节设计师" in system:
            return "plot"
        if "小说作家（Writer Agent）" in system:
            return "write"
        raise AssertionError(f"未识别的阶段 prompt：{system[:120]!r}")

    def chat(self, messages, system="", **kwargs):
        phase = self._phase(system)
        index = sum(1 for call in self.calls if call["phase"] == phase)
        value = self._plan[phase]
        self.calls.append(
            {
                "phase": phase,
                "system": system,
                "prompt": messages[-1]["content"] if messages else "",
                "kwargs": kwargs,
            }
        )
        return value(index) if callable(value) else value

    def by_phase(self, phase: str) -> list[dict]:
        return [call for call in self.calls if call["phase"] == phase]

    def phases(self) -> list[str]:
        return [call["phase"] for call in self.calls]

    def prompt_chars(self) -> int:
        return sum(len(call["system"]) + len(call["prompt"]) for call in self.calls)


@pytest.fixture
def baseline_novel(tmp_path):
    return _novel_fixture(tmp_path)


#: 固定技能库相关文本（见模块 docstring）
_STYLE_PROMPT = "【基线文风】短句为主，对白推进情节。"
_REVIEW_CRITERIA = "【基线评审判据】按角色一致、情节逻辑、文笔、节奏四项检查。"


@pytest.fixture(autouse=True)
def _isolate_skill_library(monkeypatch):
    """隔离全局技能库状态（风格/判据/预设/技能库/插件技能都可能被其它测试或用户目录改过）。

    基线只钉生成编排与 W1–W6 的接线；技能库文本属于可变内容，统一置空。
    """
    from app import skill_library as skill_library_mod
    from app import writing_presets as writing_presets_mod
    from app import writing_skills as writing_skills_mod

    manager = writing_skills_mod.writing_skill_manager
    monkeypatch.setattr("app.writing_presets.review_criteria", lambda *_a, **_kw: _REVIEW_CRITERIA)
    monkeypatch.setattr(manager, "get_writing_context", lambda *_a, **_kw: "")
    monkeypatch.setattr(manager, "plugin_skill_context", lambda *_a, **_kw: "")
    monkeypatch.setattr(writing_presets_mod, "get_preset_manager", lambda *_a, **_kw: None)
    monkeypatch.setattr(skill_library_mod, "get_skill_library", lambda *_a, **_kw: None)


def _make_agent(ai: _ScriptedAI, memory: MemoryManager, logs=None, **kwargs) -> NovelAgent:
    agent = NovelAgent(ai, memory, log_callback=(logs.append if logs is not None else (lambda _m: None)), **kwargs)
    agent._get_writing_style_prompt = lambda: _STYLE_PROMPT
    agent._call_anti_slop_check = lambda _content: []
    return agent


def _shutdown(agent: NovelAgent) -> None:
    shutdown = getattr(getattr(agent, "orchestrator", None), "shutdown", None)
    if callable(shutdown):
        shutdown(wait=False)


# ====================================================================== 主链基线


class TestFiveAgentBaseline:
    """默认自由模式（不配 config）：五阶段真跑一遍，产物 / 调用计划 / 上下文接线全钉住。"""

    def test_default_free_mode_baseline_is_stable(self, baseline_novel):
        ai = _ScriptedAI(
            plot=json.dumps(
                {
                    "type": "writing",
                    "pace": "medium",
                    "foreshadowing": [{"text": "藏经阁深处的钟声", "importance": "minor"}],
                },
                ensure_ascii=False,
            ),
            writer=WRITER_TEXT,
            reviewer=_review_json(88),
        )
        agent = _make_agent(ai, baseline_novel)
        try:
            content = agent.generate_with_collaboration(2, "第二章 藏经阁", OUTLINE, word_count=600)
        finally:
            _shutdown(agent)

        # ---- 产物 ----
        assert content == WRITER_TEXT
        assert agent.last_chapter_quality == 88
        assert agent.last_chapter_fitness is None, "自由模式不算综合分（W6 默认行为不变）"
        assert agent.needs_human_review is False

        # ---- 调用计划（成本基线）----
        assert ai.phases() == ["plot", "write", "review"], "自由模式一轮审校即通过，不得多调"
        # 2026-12-20：提示词集中到 `app/prompt_library.py` 并重写（依据 ZeroSlop /
        # deai-writing / context-aware-humanizer / writing-loop / supermemory）：
        # Writer 改为「正向要求 + 写法对照 + AI 腔自查 + 题材特征 + 风格档案」结构，
        # Reviewer 改为「可定位问题 + AI 腔自查 + 判据」，总字符数 3400 档。
        assert ai.prompt_chars() == 3517, "提示词总字符数变化必须显式更新基线（token 消耗代理指标）"
        writer_system = ai.by_phase("write")[0]["system"]
        assert "【可用工具（可选）】" in writer_system, "工具表没有交给 Writer 模型"
        assert "get_outline" in writer_system and "call_mcp_tool" not in writer_system, (
            "未启用 MCP 能力时能力工具不应出现在工具表"
        )

        # ---- W1 接线：账本伏笔进 Writer 上下文；情节分析出的伏笔入账 ----
        writer_system = ai.by_phase("write")[0]["system"]
        assert "【未回收伏笔】" in writer_system and "青铜钥匙的来历" in writer_system
        ledger_texts = {item.text for item in ForeshadowLedger.open(baseline_novel.novel_dir).all()}
        assert {"青铜钥匙的来历", "藏经阁深处的钟声"} <= ledger_texts

        # ---- W4 接线：截至上一章的状态段进了 Writer 上下文 ----
        assert "【当前状态" in writer_system
        assert "realm=炼气一层" in writer_system and "holder=林风" in writer_system
        assert "【当前状态" in state_block(baseline_novel.novel_dir, 1)

        # ---- W3 接线：审校记录里带文风体检结果（即便没有违规也写入指标）----
        from app.review_store import load_review

        record = load_review(baseline_novel.novel_dir, 2)
        assert record is not None and record.ok and record.overall == 88
        assert "metrics" in record.lint and record.lint.get("language") == "zh"

    def test_review_failure_triggers_bounded_revision_loop(self, baseline_novel):
        calls = {"review": 0}

        def review(index):
            calls["review"] += 1
            return _review_json(40, issues=["节奏太慢"], suggestions=["加快冲突"])

        ai = _ScriptedAI(
            plot=json.dumps({"type": "writing", "pace": "medium"}, ensure_ascii=False),
            writer=WRITER_TEXT,
            reviewer=review,
        )
        agent = _make_agent(ai, baseline_novel)
        agent.MAX_REVISION_ROUNDS = 2
        try:
            content = agent.generate_with_collaboration(2, "第二章 藏经阁", OUTLINE, word_count=600)
        finally:
            _shutdown(agent)

        assert ai.phases() == ["plot", "write", "review", "revise", "review", "revise"]
        assert calls["review"] == 2
        assert content == REVISION_TEXT
        assert agent.last_chapter_quality == 40
        assert agent.needs_human_review is True, "轮次耗尽仍未达标必须交人工确认"

    def test_industrial_mode_scores_fitness_on_top_of_quality(self, baseline_novel):
        """工业模式（显式阈值）才计算综合分；同一份短稿在自由模式下通过、工业模式下待人工。"""
        ai = _ScriptedAI(
            plot=json.dumps({"type": "writing", "pace": "medium"}, ensure_ascii=False),
            writer=WRITER_TEXT,
            reviewer=_review_json(95),
        )
        logs: list[str] = []
        agent = _make_agent(
            ai,
            baseline_novel,
            logs=logs,
            config={"review_mode": "industrial", "review_fitness_threshold": 0.9, "review_max_rounds": 1},
        )
        try:
            agent.generate_with_collaboration(2, "第二章 藏经阁", OUTLINE, word_count=3000)
        finally:
            _shutdown(agent)

        assert agent.last_chapter_quality == 95, "对外仍记录模型给的原分"
        assert agent.last_chapter_fitness is not None and agent.last_chapter_fitness < 0.9
        assert agent.needs_human_review is True
        assert any("待人工确认" in line for line in logs)


# ====================================================================== 合格稿基线语料


_ZH_GOOD = (
    (
        "山门拦路",
        "“把腰牌拿出来。”守门弟子伸手拦住他。\n"
        "“忘在房里了。”陆沉拍了拍衣襟，“通融一次，行不行？”\n"
        "“不行。”对方把枪杆横在门口，“门规写得清楚，无牌不进。”\n"
        "陆沉退后半步，抬头看了看天色。\n"
        "“那我在这里等。”他说，“等我师姐下山，自会替我作证。”\n"
        "“随你。”守门弟子收回长枪，“天黑之前别挡着路。”\n"
        "陆沉点点头，靠到石狮旁边站好。山风从石阶下面吹上来，他缩了缩脖子。\n"
        "“你师姐是哪一峰的？”守门弟子忽然问了一句。\n"
        "“青岚峰，苏雪。”陆沉答得很快，“她穿白衣服，剑穗是青色的。”\n"
        "“青岚峰离这儿还有多远？”守门弟子又问。\n"
        "“过了石桥往右走。”陆沉抬手指了指，“半个时辰差不多。”\n"
        "“那你快去吧。”守门弟子把路让开一半，“你师姐若是怪罪，可别提起我。”\n"
        "“不会提。”陆沉笑着拱了拱手，“多谢师兄。”\n",
    ),
    (
        "药铺议价",
        "“这味药真的只剩这一包了？”沈青把纸包举到灯下。\n"
        "“骗你做什么。”掌柜拨了拨算盘，“你要就放下银子，不要我留给别人。”\n"
        "“太贵了。”沈青把药包放回柜上，“上个月才三十文。”\n"
        "“上个月是上个月。”掌柜叹了口气，“今年雨水多，山上采不到。”\n"
        "沈青咬了咬嘴唇，从怀里摸出一只旧钱袋。\n"
        "“二十五文，行吗？”她把铜钱一枚一枚排在柜面上。\n"
        "掌柜看了她一眼，伸手把药包推了过来。\n"
        "“拿去吧。”他说，“下回别挑这时候来，天快黑了。”\n"
        "“你等等。”沈青又叫住他。\n"
        "“能不能先赊着？我明日送钱来。”\n"
        "“本店不赊账。”掌柜摇头，“这是老规矩。”\n"
        "“我把我娘留下的银钗押在这里。”沈青从头上拔下一支细钗。\n"
        "掌柜接过银钗看了看，叹了口气。\n"
        "“收好吧。”他把银钗推回去，“药你拿走，钱明日再给。”\n"
        "沈青怔了一下，连声道谢，抱着药包跑出了门。\n",
    ),
    (
        "渡口等船",
        "“船什么时候来？”阿禾蹲在渡口的木桩上问。\n"
        "“快了。”船夫把缆绳绕在手臂上，“你得先说话，说去哪儿。”\n"
        "“去对岸。”阿禾指了指雾里的灯，“找我爹。”\n"
        "“对岸大得很。”船夫笑了一声，“你爹叫什么名字？”\n"
        "“姓周，是个木匠。”阿禾站起来，“他会做会飞的木鸟。”\n"
        "船夫的手停了一下。“周木匠。”他重复了一遍，转头望向河面。\n"
        "“上船吧。”他把跳板放下来，“今天这趟不收你的钱。”\n"
        "阿禾愣了一下，赶紧踩上跳板，木板在她脚下轻轻晃了两下。\n"
        "“那你见过他吗？”阿禾又问。\n"
        "“见过一回。”船夫撑着篙，“他给我修过船桨。”\n"
        "“他手艺很好。”阿禾的声音低了下去，“就是总不回家。”\n"
        "“木匠都这样。”船夫把船撑离岸边，“活儿在哪儿，人就在哪儿。”\n"
        "“船家，你叫什么名字？”阿禾问。\n"
        "“他们都叫我老渡。”船夫笑了笑。\n"
        "阿禾把手伸进水里，河水凉得她指尖一缩。\n",
    ),
    (
        "灯下抄书",
        "“这几页抄完了吗？”先生站在案边问。\n"
        "“还差两行。”陈砚把笔搁下，“先生，这个字我总写不好。”\n"
        "“那就再写十遍。”先生指了指纸角，“写字急不得。”\n"
        "“我写。”陈砚重新蘸墨，手腕压得很低。\n"
        "灯花爆了一下，屋里暗了半瞬。\n"
        "“先生。”陈砚抬起头，“明天还能来吗？”\n"
        "“能来。”先生把灯芯挑亮，“只要你别再打瞌睡。”\n"
        "陈砚低下头笑了，笔尖在纸上慢慢落下去，墨迹圆圆地晕开。\n"
        "“先生，您以前也抄过书吗？”陈砚一边写一边问。\n"
        "“抄过。”先生把茶杯放下，“抄了整整三年。”\n"
        "“那您不觉得闷吗？”陈砚抬头看他。\n"
        "“闷。”先生笑了一声，“可抄着抄着，字就认识你了。”\n"
        "“先生，这盏灯您用了多少年？”陈砚问。\n"
        "“二十年了。”先生说，“比你的岁数还大。”\n"
        "陈砚没听懂，低头看着自己写的那些歪歪扭扭的字。\n"
        "“写吧。”先生把灯往他那边推了推，“写完这一页，我送你回去。”\n",
    ),
    (
        "客栈盘问",
        "“客官打哪儿来？”店小二一边擦桌子一边问。\n"
        "“北边。”那人把斗笠摘下来，“给间靠里的房。”\n"
        "“靠里的房只剩一间。”店小二压低了声音，“昨晚有人退的。”\n"
        "“为什么退？”那人解开披风，雨水顺着衣角落到地上。\n"
        "“不清楚。”店小二朝楼上努了努嘴，“您上去看看就知道了。”\n"
        "那人点点头，把一枚铜钱放在桌上。\n"
        "“不用找了。”他说，“把马喂饱，草料算我的钱。”\n"
        "店小二把铜钱攥在手里，回头朝后厨喊了一嗓子。\n"
        "“您的马拴在后院。”店小二又说，“草料要不要多加一升？”\n"
        "“加吧。”那人把斗笠挂在墙上，“再加一壶热酒。”\n"
        "“酒也只有一壶了。”店小二不好意思地搓手，“今天客人多。”\n"
        "“一壶就一壶。”那人坐下来，把一把短刀放在桌边。\n"
        "“客官，您这刀……”店小二小声问。\n"
        "“防身用的。”那人说，“不关你的事。”\n"
        "“热水要不要送上去？”店小二又问。\n"
        "“送一壶来。”那人答。\n"
        "“酒温好了也一起送上来。”那人又补了一句。\n"
        "“好嘞。”店小二应了一声，转身快步走向后厨。\n",
    ),
    (
        "练剑失手",
        "“再来。”师兄把木剑扛在肩上。\n"
        "“我手酸了。”小满甩了甩胳膊，“今天练了多久？”\n"
        "“一个时辰。”师兄伸出两根手指，“还差一半。”\n"
        "“你昨天明明说只要半个时辰。”小满盯着他。\n"
        "“昨天是昨天。”师兄把木剑抛给她，“接住，别废话。”\n"
        "小满慌忙接住，剑尖差点戳到自己的脚。\n"
        "“站远点。”师兄皱眉，“胳膊抬平，眼睛看剑尖。”\n"
        "“看剑尖干什么？”小满小声嘀咕，“又不是看人。”\n"
        "“因为剑尖不会骗你。”师兄说。\n"
        "“师兄，你当年也是这样练的？”小满揉着肩膀问。\n"
        "“是。”师兄把木剑接过去，“我还挨过师父三脚。”\n"
        "“三脚？”小满睁大眼睛，“他踢你哪儿？”\n"
        "“腿上。”师兄拍了拍自己的小腿，“第二天照样起来练。”\n"
        "小满咧嘴笑了，重新把胳膊抬平。\n"
        "“这回我看剑尖。”她说，“你看好了。”\n"
        "木剑在夕阳里划出一道细亮的弧线。\n",
    ),
    (
        "城门查货",
        "“车上装的什么？”守城士兵敲了敲车板。\n"
        "“布匹。”车夫跳下来，把帘子掀开，“您看，都是青布。”\n"
        "士兵弯下腰，伸手在布卷之间摸了摸。\n"
        "“底下是什么？”他指着一块鼓起来的油布问。\n"
        "“是账本。”车夫笑着说，“东家的流水账，您要过目吗？”\n"
        "“不必。”士兵直起身，往车里瞥了最后一眼。\n"
        "“走吧。”他挥了挥手，“下回记得把路引贴在车辕上。”\n"
        "车夫连声答应，把帘子放下来，转头冲前面喊了一声“驾”。\n"
        "“等一下。”士兵又叫住他。车夫心里一紧，赶紧回过头。\n"
        "“你车轮上缠了草绳，是怕被人听见响动？”士兵蹲下去看了看。\n"
        "“路不好走。”车夫陪着笑，“绳子是怕车轴响。”\n"
        "“拆下来。”士兵站起身，“城里不许这样进城。”\n"
        "“军爷，这绳子不值钱。”车夫说。\n"
        "“值不值钱不是你说了算。”士兵道。\n"
        "“那您说怎么办？”车夫问。\n"
        "车夫只好弯腰去解草绳，手心里全是汗。\n"
        "“动作快点。”士兵退到一边，“后面还有人等着。”\n",
    ),
    (
        "书院争执",
        "“这首诗哪里不好？”阿宁把纸拍在桌上。\n"
        "“太直了。”李夫子摇了摇头，“你把想说的全写出来了。”\n"
        "“写出来不对吗？”阿宁皱着眉，“诗不就是给人看的？”\n"
        "“给人看，也要留点话。”李夫子把纸推回去，“让读者自己走两步。”\n"
        "阿宁盯着那首诗看了半天。“那我把最后一句删掉。”\n"
        "“删了还剩下什么？”李夫子问。\n"
        "“剩下月亮。”阿宁说，“月亮本来就什么都没说。”\n"
        "李夫子笑了，端起茶盏抿了一口，没有再开口。\n"
        "“那我把月亮也删掉呢？”阿宁把纸拿起来。\n"
        "“删了就没有诗了。”李夫子看着她，“你今晚回去再看看。”\n"
        "“看什么？”阿宁把纸折好塞进袖子里。\n"
        "“看看月亮。”李夫子指了指窗外，“看它到底说了什么。”\n"
        "阿宁顺着他的手指望出去，院子里只有一棵枣树，树梢上挂着半块白月亮。\n"
        "“先生。”她小声说，“我好像有点明白了。”\n",
    ),
    (
        "井边打水",
        "“绳子别放太快。”王婶在井边喊。\n"
        "“我知道。”二丫咬着牙往下放绳，“水桶好沉。”\n"
        "“沉就对了，底下都是水。”王婶走过来搭了一把手。\n"
        "“拉上来了。”二丫喘着气，“王婶，今天井水怎么是浑的？”\n"
        "王婶低头往桶里看了看，脸色变了一点。\n"
        "“别喝了。”她把水桶提起来，“去叫你爹来一趟。”\n"
        "“出了什么事？”二丫追在她后面问。\n"
        "“井里有东西。”王婶头也不回，“快去。”\n"
        "二丫撒腿就往巷子口跑，辫子在背后甩得老高。\n"
        "“爹不在家。”二丫停下脚步，“他去码头搬货了。”\n"
        "“那去找你三叔。”王婶把水桶放在地上，“快去快回，别在路上玩。”\n"
        "“我没玩。”二丫委屈地应了一声，转身跑了两步，又回头问，“井里到底是什么？”\n"
        "“三叔在哪儿？”二丫问。\n"
        "“在河边的木料场。”王婶答。\n"
        "“他要是问起来呢？”二丫又问。\n"
        "“就说井水浑了。”王婶说，把桶里的水倒回井中。\n"
        "“那我去叫三叔。”二丫说。\n"
        "“你三叔在河边吗？”王婶问。\n"
        "“在木料场。”二丫答。\n"
        "“路上小心。”王婶叮嘱道。\n"
        "二丫没有再问，鞋底拍在青石板上，声音越来越远。\n",
    ),
    (
        "更夫巡夜",
        "“铛——天干物燥——”更夫把梆子敲了两下。\n"
        "“老周。”墙根下有人叫他，“过来，借个火。”\n"
        "“又是你。”更夫提着灯笼走过去，“半夜不回屋睡觉？”\n"
        "“睡不着。”那人接过火折子，“城里最近不是丢东西吗？”\n"
        "“丢东西？”老周把灯笼举高了些，“我没听说。”\n"
        "“西市丢了三个孩子。”那人点燃烟杆，“都是半夜不见的。”\n"
        "老周的手停在半空，火光晃了一下。\n"
        "“从今晚起，”他说，“你跟我一起敲更。两个人，总比一个人强。”\n"
        "“你看见什么了没有？”老周问。\n"
        "“前天夜里，西市口有一辆空车。”那人压低了嗓子，“车上没有车夫，只点着一盏灯。”\n"
        "“灯往哪儿走了？”老周把梆子夹在腋下。\n"
        "“往城隍庙去了。”那人吐出一口烟，“我跟到门口就不敢再跟。”\n"
        "“今晚我们绕城隍庙走一圈。”老周说，“你敲后梆，我敲前梆。”\n"
        "那人点点头，跟着灯笼往巷子深处走去。\n",
    ),
)

_EN_GOOD = (
    (
        "The Ferry",
        "“Are you waiting for the ferry?” the old man asked.\n"
        "“Yes,” she said. “Do you know when it arrives?”\n"
        "“Before dark,” he said. “It always comes before dark.”\n"
        "She looked at the river and pulled her coat tighter.\n"
        "“Where are you going?” she asked.\n"
        "“Across,” the man said. “My brother lives on the other side.”\n"
        "“I have never been across,” she said. “Is it very different?”\n"
        "“Not very,” he said. “The houses are smaller. The wind is the same.”\n",
    ),
    (
        "The Bookshop",
        "“Do you have the red book?” Tom asked the shopkeeper.\n"
        "“Which red book?” the shopkeeper said.\n"
        "“The one with the broken spine,” Tom said. “It was on the shelf last week.”\n"
        "“Ah,” the shopkeeper said. “Someone bought it on Monday.”\n"
        "“Did they pay a good price?” Tom asked.\n"
        "“They paid enough,” the shopkeeper said. “Why do you ask?”\n"
        "“I wanted to read it,” Tom said. “My father used to read it to me.”\n"
        "The shopkeeper looked at him for a moment, then reached under the counter and pulled out a small parcel.\n"
        "“This is the other copy,” he said. “It is yours if you bring it back.”\n",
    ),
)


def _sample_chars(text: str) -> int:
    return len("".join(text.split()))


class TestGoodProseCorpus:
    """合格稿基线：确定性体检**不得**把已知好稿判出任何问题（不误杀）。"""

    def test_corpus_is_large_enough_and_long_enough(self):
        assert len(_ZH_GOOD) + len(_EN_GOOD) >= 10, "§6.4：至少 10 篇已知好稿的基线样本"
        assert all(_sample_chars(text) >= 300 for _name, text in _ZH_GOOD), "中文样本要够长以触发对话占比判定"
        assert all(_sample_chars(text) >= 300 for _name, text in _EN_GOOD)

    @pytest.mark.parametrize(("name", "text"), _ZH_GOOD, ids=[name for name, _ in _ZH_GOOD])
    def test_good_chinese_sample_has_no_findings(self, name, text):
        report = prose_lint(text)

        assert report.language == "zh"
        assert report.ok, f"{name} 被误判：{report.codes()}"
        assert not report.has_critical, f"{name} 被误判 critical：{report.codes()}"

    @pytest.mark.parametrize(("name", "text"), _EN_GOOD, ids=[name for name, _ in _EN_GOOD])
    def test_good_english_sample_has_no_findings(self, name, text):
        report = prose_lint(text)

        assert report.language == "en"
        assert report.ok, f"{name} 被误判：{report.codes()}"
        assert not report.has_critical, f"{name} 被误判 critical：{report.codes()}"

    def test_bad_sample_is_still_blocked(self):
        """反例：语料全干净不能是因为体检失效了。"""
        report = prose_lint("众所周知，这座城已经建了三百年。")

        assert report.has_critical
        assert "omniscient_narration" in report.codes()
