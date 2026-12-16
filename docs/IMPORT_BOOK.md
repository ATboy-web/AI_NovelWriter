# 旧书导入（抽取 → 待审回执 → 逐条批准）

> 把已有书稿读进来，模型只负责**提出**要录入的角色 / 世界观 / 时间线；
> 结果先进待审回执，人逐条批准才真正写进作品库。

| 项 | 值 |
|---|---|
| 用例模块 | `app/application/import_book.py` |
| 面板 | `app/ui/panels/import_panel.py`（第 21 个面板，运维分组，`key="import"`） |
| 回执文件 | `<作品>/pending_import.json`（`version: 1`，覆盖前备份、原子写） |
| 支持格式 | `.txt` / `.md` / `.markdown` / `.docx` / `.epub` / `.pdf` |
| 条目状态 | `pending` → `approved` / `rejected` |

---

## 一、它解决什么

旧书里已经写着人物档案、世界观设定与事件年表，但此前只能手抄进记忆库。
让模型直接「抽出来就写库」有两个风险：

1. 模型抽错的名字会进入 `characters.json`，之后每一章生成都会带着它；
2. 与库中已有设定同名但不同值时，直接覆盖等于**无提示地推翻作者设定**。

所以导入做成了一个**人工闸门**：抽取永远只落回执，每条都带原文片段 `snippet`
供核对；批准才写，冲突必须显式选「新 / 旧」，拒绝绝不碰库。

---

## 二、流程与闸门

| 步 | 做什么 | 闸门 |
|---|---|---|
| 1 | `read_source_text(path)` 读源文件 | 不存在 / 不支持的后缀 / 超 20 MB / 空内容 ⇒ 直接失败 |
| 2 | `build_extraction_messages(...)` 调 AI 抽取 | `thinking_enabled=False`（结构化抽取不占思考预算） |
| 3 | `parse_extraction` → `validate_extraction` | 顶层必须是对象；schema 问题一次收齐，带错误重试**一次**；仍不过 ⇒ 失败且**不写盘** |
| 4 | `build_receipt` + `atomic_write_json(pending_import.json)` | 同名不同值标 `conflict`（旧值 / 新值并列）；完全相同标 `duplicate` |
| 5 | `ImportBook.approve(item_id, choice=...)` | 冲突未显式选 `new` / `old` ⇒ 拒绝写入；批准时**重新核对现有库**；已处理再点幂等 |
| 6 | `ImportBook.reject(item_id)` | 只改条目状态，**绝不写库** |

### 读取与截断

- 文本类直读并按 `utf-8-sig` → `gb18030` 依次尝试解码；`docx / epub / pdf`
  复用 `ReadingManager.read_book`（不新增解析依赖）；
- 送进模型的正文字数上限 `MAX_EXTRACT_CHARS = 12000`，超出部分截断，并在回执的
  `source.truncated` 里如实标注 —— 面板会提示「正文较长，只抽取了前一段」。

### 校验口径（`validate_extraction`）

- 顶层必须是 JSON 对象（`parse_json_response` 不拒顶层数组，调用点自己守卫）；
- 顶层至少出现 `characters / world / timeline` 任一键，且不能三类全空；
- `characters[*].value` 必须是非空对象；`world[*].value` 必须是对象 / 字符串 / 数组；
  `timeline[*].value` 必须是对象且 `chapter` 为正整数、`characters` 为字符串数组。

---

## 三、回执数据形状

```json
{
  "version": 1,
  "title": "旧书书名",
  "source": {"path": "...", "chars": 12000, "source_chars": 48210, "truncated": true},
  "created_at": "2026-12-16T10:00:00",
  "items": [
    {
      "id": "character:张三",
      "kind": "character",
      "name": "张三",
      "value": {"gender": "男", "identity": "船夫"},
      "snippet": "张三蹲在船头……",
      "status": "pending",
      "conflict": null,
      "duplicate": false,
      "decision": "",
      "applied": false,
      "applied_at": "",
      "updated_at": ""
    }
  ]
}
```

- **条目 id**：角色 / 世界观 = `<kind>:<name>`；时间线 = `timeline:<chapter>:<name>`；
  同批次同名条目**合并**（角色字段取并集、先到的为准；`snippet` 取第一个非空的）；
- **冲突** `conflict`：`null` 或 `{"existing": <旧值>, "incoming": <新值>}`；
  由 `probe_existing` 对比 `get_characters / get_settings / get_timeline` 得出；
- **重复** `duplicate: true`：库中已有完全相同内容，批准也**不会重复写入**；
- **写库路径**：角色走 `MemoryManager.mutate_characters`（锁内读-改-写），
  世界观走 `save_settings`（同时落 `settings.md`），时间线走 `add_event`；
- **幂等**：`approve` 对已批准 / 已拒绝条目只回报状态，不重复写；时间线不会多一条事件。

---

## 四、面板「旧书导入」

运维分组，工具条与左右分栏：

| 区域 | 内容 |
|---|---|
| 工具条 | 选择旧书文件 · 开始抽取 · 刷新；右侧徽标显示「共 N 条 · 待审 N · 冲突 N · 重复 N」 |
| 左栏 | 待审条目表：类型 · 名称 · 状态 · 冲突（可点列头排序） |
| 右栏 | 条目详情：状态、原文片段、抽取值；冲突时并列「现有值（旧）」/「抽取值（新）」；已写入显示写入时间 |
| 动作行 | 批准写入 · 采用新值写入 · 保留旧值写入 · 拒绝 |

- 抽取由 `BackgroundRunner` 在后台线程调用 AI，不阻塞界面；结束后自动重读回执；
- 冲突条目禁用普通「批准写入」、启用两路冲突按钮；拒绝与批准按条目状态动态启停
  —— 按钮置灰是体验，`ImportBook.approve` 里的校验才是契约；
- `novel.opened / novel.closed` 事件触发重载；「刷新」保留当前选中条目；
- **面板不含业务判定**：格式 / schema / 冲突比较 / 写库全在 `app/application/import_book.py`，
  面板纯函数只把条目渲染成表格行与人读文本。

---

## 五、接入与守卫

| 位置 | 改动 |
|---|---|
| `app/ui/panels/registry.py` | `NATIVE_PANEL_MODULES` 追加 `app.ui.panels.import_panel`（原生面板 8 → 9） |
| `installer/novel_app.spec` | `hiddenimports` 追加面板与 `app.application.import_book` |
| `pyproject.toml` | `[tool.coverage.run] omit` 追加 `app/ui/panels/import_panel.py` |
| `tests/test_panel_package_move.py` | 面板数断言 20 → 21 |
| `tests/test_panel_controls_mounted.py` | `EXPECTED["import"]`：7 按钮 + 2 小标题全部挂载 |

测试：`tests/test_import_book.py` 钉住纯函数边界、校验失败不落盘、拒绝不写、
批准写入且幂等、冲突 `new/old`、回执读写故障；`tests/test_import_panel.py` 钉住
纯函数渲染、面板构建与挂载、选文件 → 抽取 → 回执、逐条批准 / 拒绝 / 冲突、异常路径。

---

## 六、已知边界

- **不做模糊匹配自动合并**：只按同名判定冲突；模型给出的名字差一个字就是两条，
  宁可多问一次也不猜；
- 抽取只取正文前 12000 字：超长篇请分段另存后再导入；
- 回执只有一份（固定文件名）：同一作品再次抽取会覆盖上一份待审回执（覆盖前备份），
  已批准写入的条目不受影响；
- 不解析正文结构 / 章节切分：导入只补资料，不在作品里新建章节。
