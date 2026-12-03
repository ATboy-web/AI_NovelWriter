# CI 排障手册（GitHub Actions）

> 建立于 2026-12-03｜起因：CI/CD 自 2026-11-21 起连续红了 13 天，而**没人能看出原因**。

## 一、先解决"看不见"的问题

GitHub 的原始作业日志（`GET /actions/jobs/{id}/logs`）要求仓库 **admin** 权限，
非管理员拿到的是：

```json
{"message": "Must have admin rights to Repository.", "status": 403}
```

于是"CI 红了"这件事对贡献者和自动化排查都是不可见的 —— 只能看到"某一步失败"。

**本仓库的对策**：`test` 作业会把 pytest 日志尾部发布成一个 **check run**
（`scripts/ci_test_summary.py`），而 check run 的 `output.summary` **公开可读**：

```bash
# 不需要任何 token
curl -s "https://api.github.com/repos/<owner>/<repo>/commits/<sha>/check-runs" \
  | jq -r '.check_runs[] | select(.name|startswith("pytest summary")) | .output.summary'
```

里面直接给出 `FAILED tests/xxx.py::test_yyy - AssertionError: ...` 与
`Required test coverage of X% not reached. Total coverage: Y%`。

其它可用的公开信息：

| 想知道 | 接口 |
|---|---|
| 哪些作业失败 | `GET /commits/{sha}/check-runs` |
| 哪一步失败 | `GET /actions/runs/{run_id}/jobs` 的 `steps[].conclusion` |
| 失败注释 | `GET /check-runs/{id}/annotations`（含 Node 弃用等告警） |
| 最近是否绿过 | `GET /actions/runs?status=success` |

## 二、两次真实事故（都是"本地绿、CI 红"）

### 事故 1：mypy 没有 pin，新版本收紧规则

`app/config.py` 里 `config[PROFILES_SECTION]["active_profile"]`，`config` 是
`Dict[str, object]`。新版 mypy 判 `object` 不可下标 → 阻断清单里的模块多出 1 条错误。

- **修法**：显式收窄类型 + 防御读取；
- **防复发**：`mypy==2.3.1` 与 `ruff==0.16.7` 一起 pin（此前只 pin 了 ruff，
  注释写着"工具升级应是有意改动"，实际只做了一半）。

### 事故 2：mypy 按**运行平台**裁剪分支

`app/secure_config.py` 的 `_crypt32` / `_kernel32` 只在 `if sys.platform == "win32"`
里赋值。mypy 在 Linux 上不分析那段 ⇒ 4 条 `Cannot determine type`，
而 Windows 开发机永远看不到。

- **修法**：在类体里显式声明类型（`_crypt32: Any`）；
- **防复发**：`[tool.mypy] platform = "linux"` 固定口径，**本地绿 = CI 绿**。
  代价是 win32 专有分支不再被类型检查 ⇒ 平台专有属性必须显式声明。

> 这两条共同的教训：**"本地跑通了"不等于"CI 会绿"**。
> 凡是按平台/版本裁剪的检查（mypy 分支、依赖解析），都必须把口径钉死。

## 三、覆盖率门禁：阈值只有一个来源

`fail_under` 只在 `pyproject.toml` 定义；CI 里**禁止**出现 `--cov-fail-under`
（`tests/test_coverage_gate.py` 会拦），否则阈值有两个真相源，必然漂移。

⚠️ 但要知道一个副作用：pytest-cov 会**在 `Run tests` 这一步就执行阈值判定**，
所以覆盖率不足时表现是"测试步骤失败、`Coverage gate` 步骤被跳过"，
日志里看不到"实测多少"。

因此 `Coverage visibility` / `Backend coverage` / `Upload coverage` 三步都加了
`if: always()`：测试失败时也要把数字打出来。

## 四、红了先看这四件事

1. `Lint` 失败：先看是 `Ruff check` 还是 `Mypy`。Mypy 用**本地同一条命令**复现：
   ```bash
   grep -v '^#' scripts/mypy_blocking_modules.txt | grep -v '^[[:space:]]*$' \
     | xargs mypy --ignore-missing-imports --follow-imports=silent
   ```
   本地若是 Windows，再加 `--platform linux` 复现 CI 口径。
2. `Tests` 失败：从上面的 check run summary 里取 `FAILED` 行。
3. `Android Build` 失败：多半是 SDK 路径（`Locate Android SDK` 步骤会打印）。
4. `Security Scan` 失败：`trufflehog` 检出真凭据会直接红；`pip-audit` 目前非阻断。

## 五、工作流硬性约定

- 顶层 `permissions: contents: read`，只有 `release` 提 `contents: write`；
- 每个作业都有 `timeout-minutes`（防止卡死用例占 runner 6 小时）；
- 同 PR 连推会取消旧运行（`concurrency`），main 不取消（避免打断发布）；
- `status` 汇总判定 **lint / test / build-android / security / release 五项**，
  任何一项不是 `success` 就失败（`release` 的 `skipped` 只在非 tag 时放行）——
  漏判 `security` 会让徽章变绿而漏洞扫描是红的；漏判 `release` 会让"发版失败"与"CI 绿"同时成立；
- `release` 依赖 `[lint, test, security]`：检出真凭据时不该照样发版。

## 六、发版验证（预发布标签）

发版作业只在 `v*` 标签上跑，平时任何 PR 都碰不到它 —— 所以**改完发版相关代码，
必须真的走一遍**（2026-12-03 的 `v3.4.2-rc1` 就是为此打的）。

### 步骤

```bash
# 1) 版本号五处同改（pyproject / _FALLBACK_VERSION / 两个 README / CHANGELOG）
python - <<'PY'   # 或直接改，然后跑一致性守卫
PY
pytest tests/test_version_consistency.py -q

# 2) 本地先试跑发布说明（最容易在 tag 时才炸的一步）
python scripts/release_notes.py 3.4.2-rc1 --out /tmp/notes.md

# 3) 推 tag（annotated），触发完整流水线
git tag -a v3.4.2-rc1 -m "v3.4.2-rc1 预发布：验证发版流水线"
git push origin refs/tags/v3.4.2-rc1
```

### 验证清单（全程可用公开 API，无需 gh）

```bash
# 作业结论（含 Build EXE & Release）
curl -s "https://api.github.com/repos/<o>/<r>/actions/runs?event=push&per_page=20" \
  | jq -r '.workflow_runs[] | select(.head_branch=="v3.4.2-rc1") | "\(.id) \(.status) \(.conclusion)"'

# Release 与资产（含 GitHub 计算的 sha256）
curl -s "https://api.github.com/repos/<o>/<r>/releases/tags/v3.4.2-rc1" \
  | jq '{tag:.tag_name, prerelease, assets:[.assets[]|{name,size,digest}]}'
```

- `prerelease` 必须为 `true`（标签含 `-` 时工作流自动设置，且不占 Latest 指针）；
- 资产大小应与本地同 commit 构建同量级（±几百 KB 属正常：CI 的 Python 补丁版本
  与依赖版本可能不同，本项目没有 lockfile）；
- 资产 `digest` 是 GitHub 计算的 sha256，可直接给用户校验。

### 如果发错了

```bash
# 先删 Release（会解除 tag 与 Release 的关联），再删远端 tag
# Release：网页或 API `DELETE /repos/{o}/{r}/releases/{id}`
git push origin :refs/tags/v3.4.2-rc1
```

### 已知网络限制

`release-assets.githubusercontent.com` 在部分网络下只有 ~30 KB/s，
完整下载 28 MB 需要十几分钟（`HEAD` 1.8 秒就返回，别把"HEAD 很快"当成"下载会很快"）。
CI 侧不受影响（runner 在 GitHub 内网）。

