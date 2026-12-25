import { existsSync, readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

/**
 * 版本号**从仓库派生**，不在组件里写死。
 *
 * 修复前的缺陷：`App.tsx` 侧栏写着 `v2.5.0` —— 硬编码且严重落后于
 * `pyproject.toml` 的 `3.4.2`，且 `tests/test_version_consistency.py` 只查了
 * Python 侧几处，前端这处漏掉了（没有任何运行时症状）。
 *
 * 读取顺序（两条路径必须给出同一个版本，由测试锁死）：
 * 1. `../pyproject.toml` —— 本地开发 / 在仓库根完整 checkout 时可用，**权威源**；
 * 2. 不存在时退回 `package.json` 的 `version` —— Docker 构建上下文只有
 *    `frontend-react/`（见 frontend-react/Dockerfile 与 docker-compose 的
 *    `context: ./frontend-react`），`../pyproject.toml` 在容器里根本不存在。
 *    `tests/test_version_consistency.py` 断言 package.json 与 pyproject 相等。
 */
function readVersion(): string {
  const here = dirname(fileURLToPath(import.meta.url))

  const pyproject = resolve(here, '..', 'pyproject.toml')
  if (existsSync(pyproject)) {
    const text = readFileSync(pyproject, 'utf-8')
    const match = text.match(/^\s*version\s*=\s*["']([^"']+)["']/m)
    if (match) return match[1]
    throw new Error(`无法从 ${pyproject} 解析版本号（version = "..."），前端构建拒绝使用猜测值`)
  }

  const pkg = JSON.parse(readFileSync(resolve(here, 'package.json'), 'utf-8')) as { version?: string }
  if (!pkg.version || pkg.version === '0.0.0') {
    throw new Error('找不到 pyproject.toml，且 package.json version 仍是模板值 0.0.0 —— 拒绝构建')
  }
  return pkg.version
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  define: {
    __APP_VERSION__: JSON.stringify(readVersion()),
  },
})
