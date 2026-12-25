# 插件系统设计（v3.2）

> ⚠️ **本文档已按实际实现重写。**
> 旧版本描述的 `"type": "tool|library|exporter|ai"` 与 `settings` 块
> **在代码里不存在** —— 那是典型的「同一事实写两处必然漂移」：
> 文档写了 4 个类型名，代码只有 `writing_skill` 等 5 个且名字对不上。
> 本文的类型名一律以 `app/plugin_system.py::PLUGIN_TYPES` 为准。

## 概述

AI 小说创作工坊支持通过插件扩展功能。插件可以：

- **写作技能包**（`writing_skill`）：向写作提示词注入风格与禁用规则 —— **真实生效**
- **素材库扩充**（`library`）：为 `novel_toolkit` 的元素 / 桥段 / 描写库补条目
- **导出格式**（`exporter`）：增加导出目标 —— 合并进「格式转换」的可选格式并真正执行
- **AI 服务**（`ai_provider`）：登记额外 AI 服务 —— 进入本次会话的运行时注册表，设置页可选
- **创作工具**（`tool`）：注册为 `NovelAgent` 可调用的工具（受 `capability` 治理）

## 插件目录结构

```
~/.ai_novel_writer/
├── plugins/                  # 插件根目录（唯一来源：default_plugins_dir()）
│   └── my-plugin/
│       ├── plugin.json       # 插件配置
│       ├── main.py           # 插件入口
│       └── data/             # 插件数据（可选）
└── plugins.json              # 启用状态（{"enabled": ["my-plugin"]}）
```

路径**不要自己拼** —— 用 `plugin_system.default_plugins_dir()` /
`default_state_file()`。有守卫测试拦"在别处重复拼这个路径"。

## plugin.json 格式

```json
{
  "name": "我的插件",
  "version": "1.0.0",
  "author": "作者名",
  "description": "插件描述",
  "type": "writing_skill",
  "entry": "main.py"
}
```

| 字段 | 必需 | 说明 |
|---|---|---|
| `name` | ✅ | 插件名。只允许字母/数字/中文/下划线/连字符/点，≤64 字符 |
| `version` | — | 版本号 |
| `author` | — | 作者 |
| `description` | — | 说明 |
| `type` | — | 五种之一（见 `PLUGIN_TYPES`），缺省按"探测能力"处理 |
| `entry` | — | 入口文件名，默认 `main.py` |

**没有 `settings` 块** —— 旧文档提到的它是未实现的字段，已删除。

## 插件类型与接口

判定方式是"插件导出了哪些函数"，`type` 只是**声明**，实际以探测结果为准
（`Plugin.capabilities()`）。

### 1. 写作技能包 (writing_skill)

```python
def get_writing_skills():
    return [
        {
            "name": "去油文风",
            "prompt": "禁止使用'总而言之''不禁感叹'等陈词。",
            "rules": ["总而言之", "不禁感叹"],   # 会进 anti_slop 的额外禁用表
        }
    ]
```

消费点（**这就是它生效的地方**）：

| 能力 | 消费方 | 位置 | 作用 |
|---|---|---|---|
| `writing_skill` | `WritingSkillManager.plugin_skill_context()` | `app/writing_skills.py` | 把 `prompt` 拼进写作上下文 |
| `writing_skill` | `WritingSkillManager.plugin_ban_rules()` | `app/writing_skills.py` | 把 `rules` 交给 `AntiSlopProcessor.check_text()` |
| `writing_skill` | `NovelAgent._build_context` | `app/novel_agent.py` | 单独占一段预算（800 字）注入提示词 |
| `exporter` | `FormatConverter._plugin_exporters()` / `get_formats()` / `convert()` | `app/format_converter.py` | 合并进格式列表并真正导出 |
| `ai_provider` | `AIClient._build_runtime_registry()` | `app/ai_client.py` | 进入本次实例的运行时注册表（不污染进程级默认表） |
| `ai_provider` | `provider_choices(registry)` / `models_for_provider(..., registry)` | `app/ai_settings_ui.py` | 设置页下拉框可选中、切换模型 |
| `tool` | `NovelAgent._register_plugin_tools()` | `app/novel_agent.py` | 注册进 `self.tools`，受 `enabled_capabilities()` 治理 |

> 每个插件条目都会被带上 `capability`（`PluginManager.all_exporters()` /
> `all_ai_providers()` / `all_tools()` 自动补 `plugin:<插件名>`，插件也可显式声明）。
> 停用插件后其 `capability` 不在 `enabled_capabilities()` 中，工具表与调用入口会**一起**拒绝。

### 2. 库插件 (library)

```python
def get_library():
    return {
        "type": "elements",       # elements / bridges / descriptions
        "category": "我的分类",
        "items": [
            {"name": "元素1", "template": "..."},
        ],
    }
```

### 3. 导出插件 (exporter)

```python
def export_handler(content, title, chapters=None, metadata=None, images=None):
    return content.replace("# ", "")   # 返回 str / bytes，或写文件后返回路径

def get_exporters():
    return [
        {"name": "自定义格式", "ext": ".custom", "handler": export_handler}
    ]
```

`handler` 的两种约定（按签名自动适配）：
- 形参含 `output_file` / `output_path` / `file_path` / `path` / `out` ⇒ 直接传入目标路径，返回文件路径（若与目标不同会被搬运到目标路径）；
- 否则按 `(content, title, chapters, metadata, images)` 里 handler 接受的名字调用，返回值既可为 `str` / `bytes` / 可 JSON 序列化对象（原子写入目标文件），也可为已存在文件的路径。

> 没有 `handler` 的条目会被跳过（不显示、不导出）。执行结果走 `FormatConverter` 的原子写入（临时文件 + `os.replace`），失败时 `convert()` 返回 `None` 并在 `last_error` 里说明原因。

### 4. AI 插件 (ai_provider)

```python
def get_ai_providers():
    return [
        {"name": "我的AI", "base_url": "https://api.example.com/v1", "models": ["m1"]}
    ]
```

`base_url` 与 `name` 必填；`models` 可为 `str` 或列表（缺省允许手填模型名）。插件 AI 服务以 `plugin:<slug>_<sha1前6位>` 为 key 进入 **本实例的运行时注册表**：
- 进程级 `default_registry()` 与 `AIClient.PROVIDERS` **不变**（避免污染全局口径）；
- 认证方式固定 `Bearer`，不含思考/生图/本地/余额等能力；`base_url` 以 `/v1` 结尾时自动按「已含 v1」处理；
- 模型名里出现 `qwen` / `deepseek` 等关键字时**不会**被改发到内置厂商地址（`_detect_provider` 对 `plugin:` 前缀直接返回原 provider）。

### 5. 工具插件 (tool)

```python
def get_tools():
    return [
        {"name": "我的工具", "desc": "工具描述", "handler": my_tool_handler}
    ]
```

`handler` 必填（缺失/不可调用会被跳过）。工具名会被规范化为 ASCII 标识符 `plugin_<插件slug>_<工具slug>_<sha1前6位>`（`tool_loop` 只识别 ASCII 名），
因此中文名工具也能被 Agent 调用；不同插件的同名工具互不覆盖。

## 安装与启用（通过界面）

**打开「插件中心」面板（运维分组）即可，不需要手改文件、不需要重启。**

| 操作 | 面板位置 |
|---|---|
| 安装 | 工具条「安装插件」→ 选 `dir` / `zip` / `url` |
| 查看 | 左侧插件表（名称 / 版本 / 类型 / 状态 / 风险） |
| 安全体检 | 右侧详情区：会 import 什么、触及哪些高危符号 |
| 启用 / 停用 | 右侧「启用」/「停用」（**状态持久化**） |
| 卸载 | 右侧「卸载」（带确认） |
| 生效验证 | 底部："已生效：N 个写作技能包注入提示词 · N 个素材库扩充 · N 个导出格式 · N 个 Agent 工具 · N 个 AI 服务" |

## 🔴 安全默认

1. **插件默认不启用** —— 装完必须显式点「启用」。
2. **安装前做静态体检**（`audit_plugin`）：AST 扫描入口文件，
   列出 import 项与 `os.system` / `subprocess` / `eval` / `socket` /
   `shutil.rmtree` 等 14 个高危符号，并按 `safe` / `notice` / `high` 分级。
3. **Zip Slip 防护**：解压时逐成员校验 `is_relative_to`，
   拒绝 `../` 穿越与"前缀兄弟目录"（`/tmp/plugin_evil` 这种字符串 `startswith` 会被绕过）。
4. **安装路径限制**：卸载只允许删 `plugins_dir` 之内的目录。

### 本模块**做不到**什么（不做虚假承诺）

插件是**以本应用同等权限运行的 Python 代码**。它能读写你的文件、发起网络请求。
本模块能做的是：**限制安装路径、拒绝危险名称、启用前把风险摆出来**。
它**不能**沙箱化插件代码。定位是"降低误装风险 + 让风险可见"，
而不是"让不可信代码变安全"。

### 信任边界（装、启、跑 三层的责任划分）

| 阶段 | 系统做什么 | 系统**不**做什么 | 责任在谁 |
|---|---|---|---|
| 安装前 | 名称白名单校验；zip 解压逐成员路径校验（拒绝 `../`、拒绝"前缀兄弟目录"） | 不审查插件作者、不验签、不连网确认来源 | **用户**：只装来源可信的插件 |
| 安装后（未启用） | 静态体检（`audit_plugin`）：AST 列出 import 与 14 个高危符号，分 `safe` / `notice` / `high` 三级 | 体检结果**不是放行条**：判 `safe` 只说明"没看到危险符号"，不代表安全 | **用户**：看风险分级后再决定是否启用 |
| 启用后（运行中） | 无隔离、无沙箱、无权限裁剪；插件与主程序同进程、同账号权限 | 不拦截文件读写、不拦截网络、不限制耗时、不阻止读配置/密钥 | **用户**：启用即表示信任该插件代码 |

**一句话**：装插件 = 把别人的代码放到自己的电脑上跑。
`audit_plugin` 是"风险告知"，不是"安全保证"；界面上的风险徽标只帮你判断，
**不能**把一次恶意的 `os.system` 变成安全调用。

**给插件作者的约定**（非强制，但写了能少被用户拒装）：
- 只做声明过的能力（`get_writing_skills` / `get_library` / `get_exporters` /
  `get_tools` / `get_ai_providers`，见 `PluginManager._collect` 的五个函数名），
  别在 import 期做副作用（写文件、发请求）；
- 不在入口模块顶层动 `os` / `subprocess` / `socket` / `shutil.rmtree` —— 这些会直接被标 `high`；
- 需要落盘时写入 `plugins/<自身目录>/data/`，别往应用目录或用户文档目录写。

## 开发插件：最小示例

```python
# my-plugin/plugin.json
{
  "name": "Hello插件",
  "version": "1.0.0",
  "type": "writing_skill",
  "entry": "main.py"
}
```

```python
# my-plugin/main.py
def get_writing_skills():
    return [{
        "name": "Hello 风格",
        "prompt": "每章至少一个具体动作细节。",
        "rules": ["综上所述"],
    }]
```

装好后在「插件中心」点「启用」，底部会显示"已生效：1 个写作技能包注入提示词 · 0 个素材库扩充 · 0 个导出格式 · 0 个 Agent 工具 · 0 个 AI 服务"——
**这就是"装上了"与"生效了"的区别**。

## 计划中的插件

- [ ] 番茄小说 API 对接
- [ ] 起点中文网 API 对接
- [ ] 有声书生成（TTS）
- [ ] AI 绘图集成（ComfyUI）
- [ ] 多语言翻译
