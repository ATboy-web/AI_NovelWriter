"""章节工具推荐的领域规则（常量 + 纯函数）。

原先把「战斗/情感/修炼/…」的关键词表、命中阈值和推荐文案硬编码在
`ChapterAnalysisPanelMixin._analyze_chapter_content` 里：改一条阈值要翻 UI 文件，
也没法脱离 Tk 单测。现在规则集中在这里：

- 关键词与阈值全部是模块级常量（`*_KEYWORDS` / `*_MIN_HITS`）；
- 推荐文案也是常量元组；
- `recommend_chapter_tools(content)` 只做「命中判定 → 按固定顺序拼接」。

只依赖标准库，不碰 Tk 与文件。输出顺序与迁移前逐字一致（面板方法直接委托）。
"""

from __future__ import annotations

from typing import List, Sequence, Tuple

__all__ = [
    "APPEARANCE_KEYWORDS",
    "APPEARANCE_MIN_HITS",
    "APPEARANCE_RECOMMENDATIONS",
    "BATTLE_KEYWORDS",
    "BATTLE_MIN_HITS",
    "BATTLE_RECOMMENDATIONS",
    "CHASE_KEYWORDS",
    "CHASE_MIN_HITS",
    "CHASE_RECOMMENDATIONS",
    "CULTIVATION_KEYWORDS",
    "CULTIVATION_MIN_HITS",
    "CULTIVATION_RECOMMENDATIONS",
    "DIALOGUE_MARKS",
    "DIALOGUE_MIN_MARKS",
    "DIALOGUE_RECOMMENDATIONS",
    "EMOTION_KEYWORDS",
    "EMOTION_MIN_HITS",
    "EMOTION_RECOMMENDATIONS",
    "ENTRANCE_KEYWORDS",
    "ENTRANCE_MIN_HITS",
    "ENTRANCE_RECOMMENDATIONS",
    "FALLBACK_RECOMMENDATIONS",
    "HOT_TOPIC_KEYWORDS",
    "HOT_TOPIC_RECOMMENDATION",
    "LONG_CHAPTER_RECOMMENDATION",
    "LONG_CHAPTER_THRESHOLD",
    "SCENE_KEYWORDS",
    "SCENE_MIN_HITS",
    "SCENE_RECOMMENDATIONS",
    "SHORT_CHAPTER_RECOMMENDATION",
    "SHORT_CHAPTER_THRESHOLD",
    "recommend_chapter_tools",
]

# ---- 战斗场景 ----
BATTLE_KEYWORDS: Tuple[str, ...] = ("战", "斗", "杀", "剑", "刀", "拳", "攻", "击", "斩", "劈", "刺")
BATTLE_MIN_HITS = 3
BATTLE_RECOMMENDATIONS: Tuple[str, ...] = (
    "【桥段库 → 角色对战】检测到战斗场景，可使用「角色对战」桥段模板优化战斗描写。",
    "【描写库 → 战斗场景】建议使用「战斗场景」描写增强画面感。",
)

# ---- 情感场景 ----
EMOTION_KEYWORDS: Tuple[str, ...] = ("爱", "恨", "泪", "笑", "心", "情", "思念", "牵挂", "拥抱", "吻")
EMOTION_MIN_HITS = 3
EMOTION_RECOMMENDATIONS: Tuple[str, ...] = (
    "【桥段库 → 情侣互动】检测到情感描写，可使用「情侣互动」「情侣对话」模板。",
    "【描写库 → 情感心理】建议使用「情感心理」描写增强感染力。",
)

# ---- 修炼 / 突破 ----
CULTIVATION_KEYWORDS: Tuple[str, ...] = ("修炼", "突破", "境界", "灵气", "丹田", "功法", "渡劫", "元婴")
CULTIVATION_MIN_HITS = 2
CULTIVATION_RECOMMENDATIONS: Tuple[str, ...] = (
    "【桥段库 → 角色修炼】检测到修炼场景，可使用「角色修炼」桥段模板。",
    "【元素库 → 修炼体系】可参考「修炼体系」元素丰富设定。",
)

# ---- 登场 / 退场 ----
ENTRANCE_KEYWORDS: Tuple[str, ...] = ("登场", "出场", "降临", "出现", "走来", "离开", "消失", "死去")
ENTRANCE_MIN_HITS = 2
ENTRANCE_RECOMMENDATIONS: Tuple[str, ...] = ("【桥段库 → 角色登场/退场】检测到角色出场或离场，可使用对应桥段模板。",)

# ---- 对话 ----
#: 中文正文常见弯引号 / 直角引号，与 ASCII 直引号一并统计（每对算 2 个字符）
DIALOGUE_MARKS: Tuple[str, ...] = ('"', "“", "”", "「", "」")
DIALOGUE_MIN_MARKS = 10
DIALOGUE_RECOMMENDATIONS: Tuple[str, ...] = ("【对话推演】本章对话较多，可使用「情景对话推演」继续扩展对话。",)

# ---- 描写场景 ----
SCENE_KEYWORDS: Tuple[str, ...] = ("山", "水", "城", "宫", "殿", "天空", "大地", "森林", "海洋", "星空")
SCENE_MIN_HITS = 3
SCENE_RECOMMENDATIONS: Tuple[str, ...] = (
    "【描写库 → 自然景观/建筑描写】检测到场景描写，可使用「自然景观」或「建筑描写」增强氛围。",
)

# ---- 角色外貌 ----
APPEARANCE_KEYWORDS: Tuple[str, ...] = ("容貌", "美貌", "英俊", "潇洒", "绝美", "倾城", "飘逸", "冷峻")
APPEARANCE_MIN_HITS = 2
APPEARANCE_RECOMMENDATIONS: Tuple[str, ...] = ("【描写库 → 人物外貌】检测到外貌描写，可使用「人物外貌」描写模板。",)

# ---- 追逐 ----
CHASE_KEYWORDS: Tuple[str, ...] = ("追", "逃", "跑", "奔", "闪", "躲", "避")
CHASE_MIN_HITS = 3
CHASE_RECOMMENDATIONS: Tuple[str, ...] = ("【桥段库 → 角色追逐】检测到追逐场景，可使用「角色追逐」桥段模板。",)

# ---- 篇幅（严格小于 1500 判短；严格大于 5000 判长） ----
SHORT_CHAPTER_THRESHOLD = 1500
LONG_CHAPTER_THRESHOLD = 5000
SHORT_CHAPTER_RECOMMENDATION = "【风格转换】本章较短（{word_count}字），可使用「AI扩写」或「风格转换」丰富内容。"
LONG_CHAPTER_RECOMMENDATION = "【智能改编】本章较长（{word_count}字），可使用「AI简写」精简或「智能改编」优化节奏。"

# ---- 热点 / 幽默元素 ----
HOT_TOPIC_KEYWORDS: Tuple[str, ...] = ("搞笑", "幽默", "哈哈")
HOT_TOPIC_RECOMMENDATION = "【热点改编】本章有幽默元素，可使用「热点改编→冷笑话」增加笑点。"

# ---- 全部未命中时的兜底 ----
FALLBACK_RECOMMENDATIONS: Tuple[str, ...] = (
    "本章暂无明显特征，可尝试使用以下工具：",
    "• 风格转换 - 调整文风",
    "• AI润色 - 优化语言表达",
    "• 描写库 - 增加细节描写",
    "• 桥段库 - 添加经典桥段",
)


def _keyword_hits(content: str, keywords: Sequence[str]) -> int:
    """命中关键词个数（每个关键词只计一次，与旧实现 `sum(1 for kw in ... if kw in content)` 一致）。"""
    return sum(1 for keyword in keywords if keyword in content)


def recommend_chapter_tools(content: str) -> str:
    """按固定顺序返回本章适用的创作工具推荐文本（无命中时给兜底清单）。"""
    body = str(content or "")
    recommendations: List[str] = []

    if _keyword_hits(body, BATTLE_KEYWORDS) >= BATTLE_MIN_HITS:
        recommendations.extend(BATTLE_RECOMMENDATIONS)
    if _keyword_hits(body, EMOTION_KEYWORDS) >= EMOTION_MIN_HITS:
        recommendations.extend(EMOTION_RECOMMENDATIONS)
    if _keyword_hits(body, CULTIVATION_KEYWORDS) >= CULTIVATION_MIN_HITS:
        recommendations.extend(CULTIVATION_RECOMMENDATIONS)
    if _keyword_hits(body, ENTRANCE_KEYWORDS) >= ENTRANCE_MIN_HITS:
        recommendations.extend(ENTRANCE_RECOMMENDATIONS)

    dialogue_marks = sum(body.count(mark) for mark in DIALOGUE_MARKS)
    if dialogue_marks >= DIALOGUE_MIN_MARKS:
        recommendations.extend(DIALOGUE_RECOMMENDATIONS)

    if _keyword_hits(body, SCENE_KEYWORDS) >= SCENE_MIN_HITS:
        recommendations.extend(SCENE_RECOMMENDATIONS)
    if _keyword_hits(body, APPEARANCE_KEYWORDS) >= APPEARANCE_MIN_HITS:
        recommendations.extend(APPEARANCE_RECOMMENDATIONS)
    if _keyword_hits(body, CHASE_KEYWORDS) >= CHASE_MIN_HITS:
        recommendations.extend(CHASE_RECOMMENDATIONS)

    word_count = len(body)
    if word_count < SHORT_CHAPTER_THRESHOLD:
        recommendations.append(SHORT_CHAPTER_RECOMMENDATION.format(word_count=word_count))
    elif word_count > LONG_CHAPTER_THRESHOLD:
        recommendations.append(LONG_CHAPTER_RECOMMENDATION.format(word_count=word_count))

    if any(keyword in body for keyword in HOT_TOPIC_KEYWORDS):
        recommendations.append(HOT_TOPIC_RECOMMENDATION)

    if not recommendations:
        recommendations.extend(FALLBACK_RECOMMENDATIONS)

    return "\n\n".join(recommendations)
