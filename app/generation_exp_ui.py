"""生成层·经验与决策面板：决策检测 / 章节经验结算 / EXP 解析

从 `app/generation_ui.py` 平移而来（拆分批次 4b）；方法体逐字节复制，行为保持不变。
"""

import json
import re
import time

from app.async_runner import safe_after
from app.diagnostic_logger import get_logger
from app.parsing import parse_exp_json
from app.storage import atomic_write_text

_diag = get_logger()


class GenerationExpMixin:
    """生成层·经验与决策面板（决策检测 / 经验结算 / EXP 解析）"""

    def _auto_detect_decisions(self, chapter_num: int, content: str):
        """自动检测决策点，记录到主世界线（不生成分支）"""
        try:
            # 只在有实质内容的章节检测
            if len(content) < 500:
                return

            timeline_dir = self.current_novel_dir / "timelines"
            timeline_dir.mkdir(exist_ok=True)
            main_file = timeline_dir / "main.json"

            # 读取或创建主世界线
            if main_file.exists():
                main_data = json.loads(main_file.read_text(encoding="utf-8"))
            else:
                main_data = {"name": "主线", "events": [], "chapters": [], "branches": []}

            # 只检测新章节，已检测过的不重复
            if chapter_num in main_data.get("chapters", []):
                return

            # ⚠️ 提示词里的示例**必须能被识别并在解析后过滤掉**。
            # 实测事故：原先示例写成 `{"desc": "当时的情况", "chosen": "主角选择了什么",
            # "alternative": "可能的另一种选择"}` —— 模型把这串**原样当结果返回**，
            # 于是 `timelines/main.json` 里落盘的就是提示词的回声：
            # `events: ["第1章: 当时的情况 → 选择了「主角选择了什么」"]`，
            # 而日志还打"记录1个决策点" —— **假成功**：看着记下了真实决策，其实是示例。
            # 现改两处：① 示例值带上"示例/勿照抄"字样，抄了也一眼能认出来；
            # ② 解析后按值比对丢弃回声。
            example = {
                "desc": "【示例·勿照抄】此条仅示范 JSON 结构，请替换为本章真实情况",
                "chosen": "【示例·勿照抄】主角实际做出的选择",
                "alternative": "【示例·勿照抄】未被选中的另一条路",
            }

            system = f"""你是专业故事分析师。提取本章的关键决策点，输出JSON:
{{"decisions": [{{"desc": "...", "chosen": "...", "alternative": "..."}}]}}
字段含义：desc=决策发生时的情况；chosen=主角实际选择；alternative=未被选中的另一条路。
下面这行**只是格式示例**，其内容与本章无关，**禁止**原样输出或改写后输出：
{json.dumps([example], ensure_ascii=False)}
如果没有明显的决策点，输出[]。只检测真正影响故事走向的选择。"""

            # 1500 太小：思考一旦开启就会把预算吃光、content 为空，
            # 调用方只能看到"没记录"，看不到"为什么没记录"。显式关掉思考。
            response = self.ai_client.chat(
                [{"role": "user", "content": f"第{chapter_num}章:\n{content[:2000]}"}],
                system=system,
                max_tokens=1500,
                thinking_enabled=False,
            )
            if not response:
                self._log(f"[世界线] 第{chapter_num}章 决策检测未返回内容，跳过（不影响本章正文）")
                return

            # P2-7 收敛：此前这里是手写的三段式解析（约 55 行：括号深度追踪 →
            # 去 markdown 重试 → `"decisions"` 数组正则 + `"[{" + … + "}]"` 拼接）。
            # 前两段由 `parse_json_response` 的 Strategy 1/2/3 等价覆盖。
            data = self._parse_json_response(response, None)

            # Strategy 3（**保留**）：`"decisions"` 数组单独抽取。
            # 这一策略是 `parse_json_response` 覆盖不到的：当 AI 把
            # `"decisions": [...]` 内联在一段**本身就是坏 JSON** 的文本里时，
            # 只能靠正则定点捞出来再单独补成合法的 `{"decisions": [...]}`。
            if not isinstance(data, dict) or "decisions" not in data:
                match = re.search(r'"decisions"\s*:\s*\[([\s\S]*?)\]', response)
                if match:
                    decisions_str = "[{" + match.group(1) + "}]"
                    decisions_str = re.sub(r",\s*}", "}", decisions_str)
                    decisions_str = re.sub(r",\s*]", "]", decisions_str)
                    parsed_decisions = self._parse_json_response(decisions_str, None, is_list=True)
                    if isinstance(parsed_decisions, list):
                        data = {"decisions": parsed_decisions}

            if not data:
                self._log(f"[世界线] 第{chapter_num}章 决策结果解析失败，跳过（不影响本章正文）")
                return

            decisions = data.get("decisions", [])
            if not decisions:
                # "本章没有决策点"是合法结果，但必须说出来 —— 否则和"功能没跑"无法区分
                self._log(f"[世界线] 第{chapter_num}章 未检测到决策点")
                return

            example_values = {v for v in example.values()}
            #: 老提示词留下的回声值。旧数据里已经落盘过这些，新章节若再出现同样要拦。
            #: 保留是因为模型有惯性：改了提示词后它仍可能沿用上一版示例的措辞。
            legacy_example_values = {"当时的情况", "主角选择了什么", "可能的另一种选择"}
            blocked_values = example_values | legacy_example_values

            kept = 0
            skipped_as_example = 0
            for d in decisions:
                if not isinstance(d, dict):
                    continue
                desc = d.get("desc", d.get("description", ""))
                chosen = d.get("chosen", d.get("choice", ""))
                alternative = d.get("alternative", d.get("other", ""))
                if not desc or not chosen:
                    continue
                # 丢掉提示词示例的回声：值完全相同，或带上了示例标记
                if desc.strip() in blocked_values or chosen.strip() in blocked_values:
                    skipped_as_example += 1
                    continue
                if "示例" in desc and "勿照抄" in desc:
                    skipped_as_example += 1
                    continue
                main_data["events"].append(f"第{chapter_num}章: {desc[:80]} → 选择了「{chosen[:30]}」")
                main_data.setdefault("branches", []).append(
                    {
                        "chapter": chapter_num,
                        "decision": desc[:100],
                        "chosen": chosen[:50],
                        "alternative": alternative[:50],
                        "story": "",  # 分支故事，初始为空
                    }
                )
                kept += 1

            main_data.setdefault("chapters", []).append(chapter_num)
            # 原子写：世界线主文件被截断后 `_load` 读不回来，用户记住的决策点全丢
            atomic_write_text(main_file, json.dumps(main_data, indent=2, ensure_ascii=False))
            # 日志要如实反映"到底记了几条"：旧实现打印的是 `len(decisions)`（AI 返回的条数），
            # 即使全部是示例回声也会显示"记录1个决策点"，属于假成功。
            if kept:
                self._log(f"[世界线] 第{chapter_num}章 记录{kept}个决策点")
            elif skipped_as_example:
                self._log(
                    f"[世界线] 第{chapter_num}章 未记录决策点"
                    f"（AI 返回 {len(decisions)} 条，其中 {skipped_as_example} 条是提示词示例的回声，已跳过）"
                )

        except Exception as e:
            self._log(f"[世界线] 决策检测异常: {type(e).__name__}: {e}")

    def _award_chapter_exp(self, chapter_num: int, content: str):
        """章节完成后，AI分析角色行为自动给予EXP（基于角色做了什么）"""
        # 防止同一章节重复发放EXP
        with self._state_lock:
            if chapter_num in self._exp_awarded_chapters:
                return
            self._exp_awarded_chapters.add(chapter_num)

        try:
            if not self.character_system or not self.ai_client:
                self._log(
                    f"[角色EXP] 跳过: character_system={self.character_system is not None}, ai_client={self.ai_client is not None}"
                )
                return
            if not self.ai_client.is_configured():
                self._log("[角色EXP] 跳过: AI未配置")
                return

            # 获取当前活跃角色和配角列表
            all_chars = self.character_system.get_character_names()
            if not all_chars:
                return

            _diag.chapter_event(
                chapter_num, "EXP_ANALYSIS_START", {"characters": all_chars[:8], "content_len": len(content)}
            )

            # 对活跃角色进行行为分析（最多分析8个）
            chars_to_analyze = all_chars[:8]
            chars_str = "、".join(chars_to_analyze)

            # AI分析提示：提取角色在章节中的行为（支持正向和负向）
            system_prompt = f"""你是小说角色行为分析专家。
分析以下章节内容中，下列角色分别做了什么事情。
人生有得有失，故事中的角色也会经历成功和挫折。根据行为给予正向或负向的经验值。

可分析的角色: {chars_str}

正向行为（+EXP）：
- 重大战斗胜利/对决: 60-150
- 突破领悟/觉醒: 60-120
- 技能学习/修炼成功: 30-80
- 关键决策正确: 25-60
- 探索发现/奇遇: 20-50
- 社交结盟/帮助他人: 10-40
- 日常积极行为: 5-20

负向行为（-EXP，体现成长的代价）：
- 战斗失败/被击败: -30 to -100
- 决策失误/判断错误: -20 to -60
- 遭受背叛/被暗算: -10 to -40
- 技能使用失败/走火入魔: -20 to -80
- 失去重要物品/资源: -10 to -30
- 违背承诺/道德瑕疵: -5 to -20
- 遭遇挫折/低谷期: -5 to -15

未出场/无行动: 0

输出格式（严格JSON，键为角色名，值为action/exp/detail）：
{{"角色名": {{"action": "行为类别(+/-)", "exp": 经验值(正数或负数), "detail": "行为简述(15字内)"}}}}
示例: {{"主角名": {{"action": "战斗失败", "exp": -50, "detail": "被强敌击败重伤"}}}}

重要：只输出JSON，不要任何其他文字！"""

            # 采样策略：开头+中间+结尾，覆盖全文角色行为
            if len(content) > 3000:
                mid = len(content) // 2
                sample = content[:1500] + "\n...\n" + content[mid - 500 : mid + 500] + "\n...\n" + content[-1000:]
            else:
                sample = content

            # 重试机制（增加到3次）
            response = None
            for attempt in range(3):
                try:
                    # 简化prompt，明确要求只输出JSON
                    simple_prompt = f"""分析第{chapter_num}章中角色行为，输出JSON。

角色列表: {chars_str}

章节内容:
{sample}

输出格式（只输出JSON，不要分析过程）:
{{"角色名": {{"action": "行为", "exp": 数值, "detail": "简述"}}}}"""

                    self._log(f"[角色EXP] 第{attempt + 1}次调用AI...")
                    response = self.ai_client.chat(
                        [{"role": "user", "content": simple_prompt}],
                        system=system_prompt,
                        max_tokens=3000,  # 增大token以容纳思考+JSON
                    )

                    # 详细日志
                    self._log(
                        f"[角色EXP] 第{attempt + 1}次响应: type={type(response).__name__}, len={len(response) if response else 0}"
                    )

                    # 检查响应是否有效
                    if response and len(response.strip()) > 10:
                        self._log(f"[角色EXP] 第{attempt + 1}次调用成功，响应长度: {len(response)}")
                        break
                    else:
                        self._log(f"[角色EXP] 第{attempt + 1}次响应为空或过短: {repr(response)[:100]}")
                        response = None

                except Exception as e:
                    self._log(f"[角色EXP] 第{attempt + 1}次调用异常: {type(e).__name__}: {e}")
                    response = None

                if attempt < 2:
                    self._log(f"[角色EXP] 重试{attempt + 2}/3...")
                    time.sleep(3)

            if not response:
                self._log("[角色EXP] 3次调用均失败，跳过本次EXP发放")
                _diag.chapter_event(chapter_num, "EXP_NO_RESPONSE", {"chars": chars_str, "attempts": 3})
                return

            _diag.chapter_event(
                chapter_num, "EXP_AI_RESPONSE", {"response_len": len(response), "response_preview": response[:200]}
            )

            # 解析JSON（增强容错）
            behaviors = self._parse_exp_json(response)
            if not behaviors:
                self._log(f"[角色EXP] JSON解析失败: {response[:100]}")
                _diag.chapter_event(chapter_num, "EXP_JSON_PARSE_FAILED", {"response": response[:200]})
                return

            # 发放EXP（支持正向和负向，含模糊角色名匹配）
            total_exp = 0
            logs = []
            for char_name, behavior in behaviors.items():
                if not isinstance(behavior, dict):
                    continue
                try:
                    exp = int(behavior.get("exp", 0))
                    exp = max(-200, min(200, exp))  # 钳位EXP范围
                except (ValueError, TypeError):
                    continue
                if exp == 0:
                    continue  # 跳过无行动
                action = behavior.get("action", "行为")
                detail = behavior.get("detail", "")

                # 查找角色（精确匹配 → 前缀匹配）
                char = self.character_system.get_character(char_name)
                if not char:
                    # 优先精确匹配，其次前缀匹配
                    best_match = None
                    best_score = 0
                    for real_name in all_chars:
                        if real_name == char_name:
                            best_match = real_name
                            best_score = 100
                            break
                        # 前缀匹配（如"林风"匹配"林"）
                        if real_name.startswith(char_name) or char_name.startswith(real_name):
                            score = len(real_name)  # 更长的匹配更精确
                            if score > best_score:
                                best_match = real_name
                                best_score = score
                    if best_match:
                        char = self.character_system.get_character(best_match)
                        char_name = best_match
                if not char:
                    continue

                try:
                    result = char.add_exp(exp)
                    self.character_system.save_character(char_name)
                    total_exp += exp
                except Exception as e:
                    self._log(f"[角色EXP] {char_name} add_exp失败: {e}")
                    continue

                # 正向: 升级提示
                if exp > 0 and result.get("leveled_up"):
                    logs.append(f"{char_name}({action}) +{exp}EXP → 升级 Lv.{result['current_level']}")
                elif exp < 0 and result.get("leveled_down"):
                    logs.append(f"{char_name}({action}) {exp}EXP → 降级 Lv.{result['current_level']}")
                elif exp < 0:
                    logs.append(f"{char_name}({action}) {exp}EXP | {detail}")
                else:
                    logs.append(f"{char_name}({action}) +{exp}EXP | {detail}")

            if logs:
                self._log(f"[角色EXP] 第{chapter_num}章 共{total_exp}EXP | " + " | ".join(logs[:5]))
                _diag.chapter_event(
                    chapter_num,
                    "EXP_AWARDED",
                    {"total_exp": total_exp, "characters_awarded": len(logs), "details": logs[:5]},
                )
                safe_after(self.root, self._update_char_display)
            else:
                self._log(f"[角色EXP] 第{chapter_num}章 未检测到角色有效行为")
                _diag.chapter_event(chapter_num, "EXP_NO_ACTION", {"behaviors_sample": str(behaviors)[:200]})

        except Exception as e:
            self._log(f"[角色EXP] 分析失败: {e}")
            _diag.log("ERROR", "award_chapter_exp", {"chapter": chapter_num}, error=e)
            import traceback

            self._log(traceback.format_exc())

    def _parse_exp_json(self, response: str) -> dict:
        """解析EXP分析的JSON响应（增强容错）

        P2-6: 纯逻辑已抽取至 app.parsing.parse_exp_json（可独立单测）。
        """
        return parse_exp_json(response)
