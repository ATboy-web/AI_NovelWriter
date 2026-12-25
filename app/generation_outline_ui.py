"""生成层·大纲与角色设定面板：设定 / 角色 / 大纲 / 整体大纲 / 故事大纲

从 `app/generation_ui.py` 平移而来（拆分批次 4a）；方法体逐字节复制，行为保持不变。
"""

import threading
import time

from app.async_runner import safe_after


class GenerationOutlineMixin:
    """生成层·大纲与角色设定面板（设定 / 角色 / 大纲）"""

    def _gen_settings(self):
        """生成世界观"""
        if not self._check_ready():
            return
        if hasattr(self, "_gen_running") and self._gen_running:
            self._log("生成任务正在进行中，请勿重复点击")
            return

        self._gen_running = True

        def run():
            try:
                meta = self._get_meta()
                self.agent.generate_settings(meta["genre"], meta["title"], meta.get("concept", ""))
                self._log("世界观设定已保存到 memory/settings.json")
            except Exception as e:
                self._log(f"生成失败: {e}")
            finally:
                self._gen_running = False

        threading.Thread(target=run, daemon=True).start()

    def _gen_characters(self):
        """生成角色"""
        if not self._check_ready():
            return
        if hasattr(self, "_gen_running") and self._gen_running:
            self._log("生成任务正在进行中，请勿重复点击")
            return

        self._gen_running = True

        def run():
            try:
                meta = self._get_meta()
                self.agent.generate_characters(meta["genre"], meta["title"])
                self._log("角色档案已保存")

                # 同步到 charsystem 和 characters/ 目录
                self._sync_memory_chars_to_dir()
            except Exception as e:
                self._log(f"生成失败: {e}")
            finally:
                self._gen_running = False

        threading.Thread(target=run, daemon=True).start()

    def _gen_outline(self):
        """生成大纲 - 根据当前选择的类型"""
        if not self._check_ready():
            return
        if hasattr(self, "_gen_running") and self._gen_running:
            self._log("生成任务正在进行中，请勿重复点击")
            return

        outline_type = self.outline_type_var.get()
        self._gen_running = True

        def run():
            try:
                meta = self._get_meta()

                if outline_type == "章节大纲":
                    # 生成章节大纲 — 使用 total_chapters（用户设定的总章数）
                    real_total = meta.get("total_chapters", meta.get("chapter_count"))
                    # 大题纲分批生成，超过50章先打前站
                    outline_count = min(real_total, 50) if real_total > 10 else real_total
                    new_outline = self.agent.generate_outline(
                        meta["genre"],
                        meta["title"],
                        outline_count,
                        concept=meta.get("concept", ""),
                        total_chapters=real_total,  # 真实总章数，防止阶段计算偏差
                    )
                    with self._state_lock:
                        self.outline = new_outline
                    self._novel_store().write_outline(new_outline)
                    self._log("章节大纲已保存到 outline.json")

                elif outline_type == "整体大纲":
                    # 生成整体大纲
                    self._log("正在生成整体大纲...")
                    concept = meta.get("concept", "")
                    overall = self._generate_overall_outline(meta, concept, self.outline)
                    self._save_overall_outline(overall)
                    self._log("整体大纲已保存到 outlines/overall.json")

                elif outline_type == "故事大纲":
                    # 生成故事大纲
                    self._log("正在生成故事大纲...")
                    concept = meta.get("concept", "")
                    stories = self._generate_story_outlines(meta, concept, self.outline)
                    self._save_story_outlines(stories)
                    self._log("故事大纲已保存到 outlines/stories.json")

                # GUI操作在主线程
                safe_after(self.root, self._refresh_outline_list)
            except Exception as e:
                self._log(f"生成失败: {e}")
            finally:
                self._gen_running = False

        threading.Thread(target=run, daemon=True).start()

    def _generate_overall_outline(self, meta: dict, concept: str = "", chapter_outline: list = None) -> list:
        """生成整体大纲 — 带概念上下文和重试"""
        real_total = meta.get("total_chapters", meta.get("chapter_count", 100))
        protagonist = meta.get("protagonist", "")

        context_lines = [
            f"小说类型：{meta['genre']}",
            f"标题：{meta['title']}",
            f"全书总章数：{real_total}章",
            f"当前批次大纲：{meta.get('chapter_count', len(chapter_outline) if chapter_outline else '?')}章",
        ]
        if protagonist:
            context_lines.insert(0, f"主角名：{protagonist}")
        if concept:
            context_lines.insert(0, f"核心概念（用户想法）：{concept}")
        if chapter_outline:
            titles = [c.get("title", f"第{i + 1}章") for i, c in enumerate(chapter_outline[:10])]
            context_lines.append(f"已有章节标题：{' → '.join(titles)}")
        prompt = "\n".join(context_lines)

        protagonist_hint = ""
        if protagonist:
            protagonist_hint = f"\n【重要】本小说主角名为「{protagonist}」，所有描述必须围绕「{protagonist}」展开！"

        system = f"""你是专业小说大纲规划师。请根据小说的核心概念和章节标题，生成整体大纲，包含：
1. 故事主线（一句话概括）
2. 主要冲突（2-3个）
3. 高潮节点（2-3个关键转折点）
4. 结局走向
{protagonist_hint}

严格输出合法JSON数组，不要添加任何额外文字。注意：所有字符串值必须用双引号；每个对象的最后一个键值对后不能有逗号。
输出格式：[{{"title": "故事主线", "description": "详细描述", "chapter_range": "第1-5000章"}}, ...]"""

        last_error = None
        for attempt in range(3):
            try:
                response = self.ai_client.chat([{"role": "user", "content": prompt}], system=system, max_tokens=4096)
                if not response or len(response.strip()) < 20:
                    # 打印调试信息帮助诊断
                    resp_len = len(response) if response else 0
                    self._log(f"[整体大纲] AI响应异常 (长度={resp_len})，等待重试({attempt + 1}/3)...")
                    if resp_len > 0:
                        self._log(f"[整体大纲] 响应预览: {response.strip()[:200]}")
                    time.sleep(5)
                    continue
                result = self._parse_json_response(response, [])
                # 标准化：确保返回列表
                if isinstance(result, dict) and "title" in result:
                    result = [result]
                if result and isinstance(result, list) and len(result) > 0:
                    self._log(f"整体大纲生成成功 ({len(result)}项)")
                    return result
                else:
                    self._log(f"[整体大纲] 解析结果为空，等待重试({attempt + 1}/3)...")
                    time.sleep(5)
            except Exception as e:
                last_error = e
                if attempt < 2:
                    self._log(f"整体大纲生成重试 {attempt + 2}/3...")
                    time.sleep(5)

        # 降级：从章节大纲提取有意义的信息
        self._log(f"整体大纲AI生成失败，使用降级方案: {last_error}")
        # 从章节大纲提取关键事件
        key_events = []
        if chapter_outline:
            for item in chapter_outline[:5]:
                title = item.get("title", "")
                if title:
                    key_events.append(title)
        events_text = "、".join(key_events) if key_events else "主角面临核心困境与挑战"

        fallback = [
            {
                "title": "故事主线",
                "description": f"小说《{meta['title']}》：{meta.get('concept', '')[:200]}。主角{protagonist}在阴阳交界处重生，逐步揭开岛屿秘密。",
                "chapter_range": f"第1-{real_total}章",
            },
            {
                "title": "主要冲突",
                "description": f"{protagonist}被阳人和阴人双重排斥，需在夹缝中求生并证明自己。关键事件：{events_text}",
                "chapter_range": f"第1-{real_total * 2 // 3}章",
            },
            {
                "title": "高潮节点",
                "description": f"{protagonist}掌握阴阳之力后，面对岛屿最大秘密的揭示，引发阴阳两域的终极对决",
                "chapter_range": f"第{real_total * 4 // 5 - 10}-{real_total * 4 // 5 + 10}章",
            },
            {
                "title": "结局走向",
                "description": f"{protagonist}打破阴阳隔阂，重塑岛屿秩序，或选择离开这个不属于他的世界",
                "chapter_range": "最后20章",
            },
        ]
        return fallback

    def _generate_story_outlines(self, meta: dict, concept: str = "", chapter_outline: list = None) -> dict:
        """生成故事大纲 — 带概念上下文和重试"""
        real_total = meta.get("total_chapters", meta.get("chapter_count", 100))
        protagonist = meta.get("protagonist", "")

        context_lines = [
            f"小说类型：{meta['genre']}",
            f"标题：{meta['title']}",
            f"全书总章数：{real_total}章",
            f"当前批次大纲：{meta.get('chapter_count', len(chapter_outline) if chapter_outline else '?')}章",
        ]
        if protagonist:
            context_lines.insert(0, f"主角名：{protagonist}")
        if concept:
            context_lines.insert(0, f"核心概念（用户想法）：{concept}")
        if chapter_outline:
            titles = [c.get("title", f"第{i + 1}章") for i, c in enumerate(chapter_outline[:10])]
            context_lines.append(f"已有章节标题：{' → '.join(titles)}")
        prompt = "\n".join(context_lines)

        protagonist_hint = ""
        if protagonist:
            protagonist_hint = f"\n【重要】本小说主角名为「{protagonist}」，所有故事线必须围绕「{protagonist}」展开！"

        system = f"""你是专业小说大纲规划师。请根据小说的核心概念和章节标题，生成简洁有力的故事大纲。

要求：
1. 主线故事：核心情节推进线（3-8个关键事件）
2. 副线故事：次要线索或隐藏真相线（2-4个关键事件）
{protagonist_hint}

📌 输出格式（仅JSON，无其他文字）：
{{"主线": {{"title": "短标题", "summary": "1-2句话概要", "key_events": ["事件1","事件2","事件3"]}}, "副线": {{"title": "短标题", "summary": "1-2句话概要", "key_events": ["事件1","事件2"]}}}}

⚠️ JSON语法：所有字符串用双引号，冒号后无多余空格，最后一项后不加逗号。"""

        last_error = None
        for attempt in range(3):
            try:
                response = self.ai_client.chat([{"role": "user", "content": prompt}], system=system, max_tokens=4096)
                if not response or len(response.strip()) < 20:
                    last_error = f"empty_response_attempt_{attempt + 1}"
                    self._log(f"[故事大纲] AI响应为空，等待重试({attempt + 1}/3)...")
                    time.sleep(5)
                    continue
                result = self._parse_json_response(response, {})
                if result and isinstance(result, dict) and len(result) > 0:
                    self._log(f"故事大纲生成成功 ({len(result)}条故事线)")
                    return result
                else:
                    last_error = f"parse_failed_attempt_{attempt + 1}"
                    self._log(f"[故事大纲] 解析结果为空，等待重试({attempt + 1}/3)...")
                    time.sleep(5)
            except Exception as e:
                last_error = str(e)[:200]
                if attempt < 2:
                    self._log(f"故事大纲生成重试 {attempt + 2}/3...")
                    time.sleep(5)

        # 降级：从章节大纲和概念提取有意义的故事线
        self._log(f"故事大纲AI生成失败，使用智能降级方案: {last_error}")
        # 从章节大纲提取关键事件
        key_events = []
        if chapter_outline:
            for item in chapter_outline[:12]:
                title = item.get("title", "")
                if title and len(title) > 1:
                    key_events.append(title)
        if not key_events:
            key_events = ["开端", "发展", "转折", "高潮", "结局"]

        # 从概念中提取世界观描述
        world_desc = ""
        if concept:
            world_desc = concept[:80] + ("..." if len(concept) > 80 else "")
        else:
            world_desc = f"{meta.get('genre', '玄幻')}世界"

        protagonist_name = protagonist or "主角"
        fallback = {
            "主线": {
                "title": f"《{meta['title']}》— {protagonist_name}的征程",
                "summary": f"在{world_desc}中，{protagonist_name}踏上冒险之路，经历重重考验，最终成长为独当一面的存在。",
                "key_events": key_events[:8],
            },
            "副线": {
                "title": "隐藏的真相",
                "summary": f"在{protagonist_name}的旅途背后，一个更深的秘密正在浮现。古老的力量、失落的传承、敌友难辨的关系交织在一起。",
                "key_events": key_events[4:8]
                if len(key_events) >= 8
                else ["揭示第一个秘密", "发现核心线索", "真相大白"],
            },
        }
        return fallback
