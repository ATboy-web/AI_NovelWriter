# 未覆盖分支说明（不可达 / 环境依赖）

> 生成于 2026-11-29｜覆盖率 **99.33%**（CI 口径 `-k "not Tk"`）｜未覆盖 **114 行 / 38 文件**

## 为什么要有这份文档

覆盖率到 99% 以后，剩下的每一行都值得问一句「**它到底能不能被走到**」。
强行写"测试假绿"（用例通过但目标行没跑）比不测更糟 —— 它给了虚假的安全感。

这份文档把剩余 114 行分成三类，逐条给出**不可达的理由或依赖的外部条件**。
如果哪天前提变了（比如加了 loguru 兜底、改了策略链），对应的行会变成可达，
那时应当回来补测。

---

## 一、模块级 `except ImportError` 兜底（21 行）—— 依赖被打包裁剪

| 文件 | 行 | 内容 |
|---|---|---|
| `novel_agent.py` | 13-16 | `from loguru import logger` 失败 → `logging.getLogger` |
| `novel_agent.py` | 70-71 | `diagnostic_logger` 导入失败 → `_diag = None` |
| `memory_manager.py` | 17-20 | 同 loguru 兜底 |
| `image_generator.py` | 34-37 | 同 loguru 兜底 |
| `ai_client.py` | 56-57 | `diagnostic_logger` 导入失败 → `_diag_logger = None` |
| `character_system.py` | 13-16 | 同 loguru 兜底 |

**为什么不可达**：`app/storage.py` 第 35 行是**裸导入** `from loguru import logger`（无 try），
而 `storage` 被 `config` → 几乎所有模块依赖。所以缺 loguru 时整个 `app` 包都导入不了，
下游那些兜底永远走不到。

**这条已用哨兵断言钉住**：`tests/test_novel_agent_tail.py::TestModuleLevelImportFallbacks::
test_upstream_storage_still_hard_depends_on_loguru` —— 上游哪天加了兜底，它会红。

`diagnostic_logger` 的兜底（70-71 / 56-57）**可以**用子进程隔离测到，
但 `novel_agent` 那条已由子进程用例覆盖了一半（`_diag is None` 分支），
`ai_client` 的同类兜底价值更低（只影响诊断日志）。

---

## 二、真正的不可达分支（约 20 行）

### 2.1 `parsing.parse_exp_json` 的 Strategy 2（5 行：669/671/673/691-692）

```python
# Strategy 1：从原串找 { ... } 并 json.loads
json_str = re.sub(r",\s*}", "}", json_str)   # ← Strategy 1 有尾逗号清理
json_str = re.sub(r",\s*]", "]", json_str)
try: result = json.loads(json_str)

# Strategy 2：剥掉 markdown 围栏后重来
cleaned = response.strip()
if cleaned.startswith("```json"): cleaned = cleaned[7:]   # 669
...
if cleaned.endswith("```"): cleaned = cleaned[:-3]        # 673
```

**不可达理由**：Strategy 2 的截取逻辑（找 `{`、深度追踪到匹配的 `}`）与 Strategy 1 **完全相同**，
只是输入少了几行围栏 —— 截出来的子串**逐字节相同**。而 Strategy 1 **额外**做了尾逗号清理
（Strategy 2 没有）。所以：

> Strategy 1 失败的 JSON，Strategy 2 必然也失败（它的清理更少）。

Strategy 2 是一段**冗余实现**。除非将来给它加上 Strategy 1 没有的容错，否则永远走不到。

**建议**：可删（约 25 行），但涉及行为不变性，留待单独评审。

### 2.2 `parsing.parse_json_response` 的顶层类型判定（2 行：585/587）

```python
if opener == "{" and not isinstance(parsed, dict):
    continue
if opener == "[" and not isinstance(parsed, list):
    continue
```

**不可达理由**：`opener` 是候选串的第一个非空白字符。以 `{` 开头的 JSON 文本
`json.loads` 只可能得到 dict（或抛异常），不可能得到 list。反之同理。

这两行是"防御性复制"——但从语法上就不成立。

### 2.3 `build_context._compress_active_characters`（1 行：96）

```python
for name in active_names:
    ...
    if category == "无名小卒" and name not in active_names:   # ← 恒假
        continue
```

**不可达理由**：外层循环已遍历 `active_names`，`name not in active_names` 恒为假。
注释想表达的"无名小卒只有活跃时才显示"由外层循环本身保证。

### 2.4 `diagnostic_logger.export_recent`（1 行：384）

```python
if cat == "ERROR" or entry.get("error"):    # ← 先命中
    ...
elif cat == "API_CALL":
    ...
    if entry.get("error"):                   # ← 384，永远进不来
        report.append(f"   失败: ...")
```

**不可达理由**：两条判据重叠。只要 `error` 非空，第一条就命中，同一条 entry
永远进不了 `elif cat == "API_CALL"` 里的 `if entry.get("error")`。

### 2.5 `mcp_system._call_stdio` 的 `finally` 里 kill（1 行：511）

**不可达理由**：`proc.communicate()` 的语义是"等进程**结束**并收完输出"，
所以它正常返回时进程必然已退出（`poll()` 不为 None）；超时分支里已先 `kill()`。

试过让子进程"关掉三个管道但继续 sleep" —— `communicate` 仍等到进程真正退出，
走到的是**超时**分支，不是这一行。

### 2.6 `format_converter.convert` 末尾的 `return None`（1 行：146）

**不可达理由**：`SUPPORTED_FORMATS` 与 `if/elif` 链一一对应，
开头的格式校验已挡住未知格式，函数体必然在某分支 return。

---

## 三、依赖外部环境（约 30 行）

| 位置 | 行数 | 依赖 |
|---|---|---|
| `writing_stages.py` 309-311 / 346-347 | 5 | 需要 `writing_presets` 或 `parse_json_response` **抛异常**（正常不会） |
| `generate_characters.py` 166 / 282-283 / 289 / 303 | 5 | 需要"部分解析成功""0 个有效角色""memory_dir 无 novel_dir"等特定分支 |
| `dialogs.py` 360 / 368 | 2 | 需要真实 Tk 弹窗 + 无选中项（`edit_items` 内部回调） |
| `dialogs.py` 633 / 635 | 2 | `_messagebox` 的延迟导入（只在真实弹窗时走） |
| `theme_switch.py` 107-108 / 151 | 3 | 需要已销毁的 Canvas / ttk.Widget 分支 |
| `secure_config.py` 196-199 | 3 | 密钥轮换时的备份改名失败（需要真实文件占用） |
| `rework.py` 187 / 408 / 568 | 3 | 需要队列文件/输出目录的特定故障组合 |
| `panels/legacy.py` 234-236 | 3 | 迁移面板的外壳构建（需真实 Tk） |
| `novel_toolkit.py` 59 / 66-67 | 3 | 59 是"环境变量为空时退化成裸文件名"的防御（候选构造不会产生裸名） |
| `novel_store.py` 101 / 142 / 158 | 3 | 存储层故障注入（原子写失败等） |
| `lineage.py` 232-234 / `events/bus.py` 148-149 / 161 | 6 | 父代不可读、订阅者抛异常等 |
| `adapters/child_writer.py` 26-28 / `file_lineage.py` 71-72 | 6 | 适配器降级路径 |
| 其余 1-2 行的文件 | ~15 | 各自的单行 except / break |

---

## 四、为什么不继续压

1. **阈值已放到 98.6，上界 102.6 > 100 ⇒ 棘轮永久失效**。
   覆盖率最大就是 100%，继续抬阈值只会逼人写假绿用例。
2. **剩余行里约 41 行已证明不可达**（第二节）。剩下的是环境依赖与零碎单行。
3. **价值递减**：从 98.55% → 99.33% 这一轮补了 132 行，
   覆盖的是"回滚/降级/上限"这类**有真实后果**的分支；再往下主要是
   "某个 except 只记录日志"的同构重复。

---

## 五、如果要继续

优先顺序（按"错了会怎样"排）：

1. `writing_stages.py` 的 309-311（取判据失败 → 用最小判据）—— 影响评审质量；
2. `generate_characters.py` 的 282-303（0 个有效角色时的告警）—— 影响用户是否知道"没存上"；
3. `secure_config.py` 196-199（密钥轮换备份）—— 影响能否回滚；
4. 其余按文件顺序扫尾。

不建议做：`parsing` 的 Strategy 2（可删而非可测）、模块级 ImportError 兜底（前提不成立）。
