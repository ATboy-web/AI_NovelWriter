import { useState } from 'react'
import { getApiKey, setApiKey } from '../api'

/**
 * 设置页保存两样东西，作用范围不同：
 *
 * 1. `ai_novel_settings`（localStorage）—— **本机浏览器**的偏好，不发后端
 *    （后端没有 `/settings` 端点 —— 别发一个注定 404 的请求）。
 * 2. `anw_api_key`（经 `api.ts::setApiKey`）—— **真正会生效**的东西：
 *    `apiPost` 每次请求都从它读 `X-API-Key`。后端默认 `ENABLE_AUTH=true` 时，
 *    没有这个 Key 所有请求都是 401。
 *
 * 修复前的缺陷：API Key 在 `api.ts` 里只有 `getApiKey()` 的读路径，
 * `setApiKey()` **零调用** ⇒ 界面上没有地方能填 Key，Web 端在开启鉴权的
 * 默认部署下「无论如何都调不通」。这里补上输入框并把两条写路径分开说明。
 */
interface Settings {
  api_provider: string
  api_url: string
  api_key: string
  model: string
  context_window: number
  temperature: number
  img_provider: string
  img_url: string
}

const DEFAULT_SETTINGS: Settings = {
  api_provider: 'ollama',
  api_url: 'http://localhost:11434',
  api_key: '',
  model: 'qwen3.6',
  context_window: 32000,
  temperature: 0.8,
  img_provider: 'comfyui',
  img_url: 'http://localhost:8188',
}

const SETTINGS_STORAGE = 'ai_novel_settings'

/** 从 localStorage 读初始值：放 `useState(惰性初始化)` 里，不走 effect（避免级联渲染）。 */
function loadSettings(): Settings {
  try {
    const saved = localStorage.getItem(SETTINGS_STORAGE)
    if (!saved) return DEFAULT_SETTINGS
    const parsed = JSON.parse(saved) as Partial<Settings>
    return { ...DEFAULT_SETTINGS, ...parsed }
  } catch {
    // 隐私模式下 localStorage 不可用 / 存了坏 JSON —— 回落到默认值
    return DEFAULT_SETTINGS
  }
}

export default function Settings() {
  const [settings, setSettings] = useState<Settings>(loadSettings)
  const [saved, setSaved] = useState(false)
  // 鉴权 Key 单独一份状态：它的存储位置与 settings 不同（见文件头说明）
  const [apiKey, setApiKeyState] = useState<string>(getApiKey)

  const handleSave = () => {
    localStorage.setItem(SETTINGS_STORAGE, JSON.stringify(settings))
    setApiKey(apiKey.trim())
    setSaved(true)
    setTimeout(() => setSaved(false), 2000)
  }

  const update = (key: keyof Settings, value: string | number) => {
    setSettings(prev => ({ ...prev, [key]: value }))
  }

  return (
    <div>
      <div className="page-header">
        <h1>系统设置</h1>
        <p>配置AI模型和应用参数</p>
      </div>

      <div className="card">
        <h3 style={{ marginBottom: 16 }}>后端访问凭据</h3>
        <p style={{ fontSize: 13, color: 'var(--text-secondary)', marginBottom: 12 }}>
          后端开启鉴权（默认 <code>ENABLE_AUTH=true</code>）时，所有请求都要带{' '}
          <code>X-API-Key</code>。此处填写的 Key 会存到本机浏览器并自动附加到每次请求。
          留空表示不使用鉴权（仅适合本地开发）。
        </p>
        <div style={{ marginBottom: 12 }}>
          <label style={{ display: 'block', marginBottom: 6, fontSize: 14 }}>API Key</label>
          <input
            className="input"
            type="password"
            value={apiKey}
            onChange={e => setApiKeyState(e.target.value)}
            placeholder="与后端环境变量 API_KEYS 中的一个值一致"
            autoComplete="off"
          />
        </div>
      </div>

      <div className="card">
        <h3 style={{ marginBottom: 16 }}>AI模型配置</h3>
        <div style={{ marginBottom: 12 }}>
          <label style={{ display: 'block', marginBottom: 6, fontSize: 14 }}>API提供商</label>
          <select
            className="input"
            value={settings.api_provider}
            onChange={e => update('api_provider', e.target.value)}
          >
            <option value="ollama">Ollama (本地)</option>
            <option value="openai">OpenAI</option>
            <option value="deepseek">DeepSeek</option>
            <option value="claude">Claude</option>
            <option value="custom">自定义</option>
          </select>
        </div>
        <div style={{ marginBottom: 12 }}>
          <label style={{ display: 'block', marginBottom: 6, fontSize: 14 }}>API地址</label>
          <input
            className="input"
            value={settings.api_url}
            onChange={e => update('api_url', e.target.value)}
            placeholder="http://localhost:11434"
          />
        </div>
        {settings.api_provider !== 'ollama' && (
          <div style={{ marginBottom: 12 }}>
            <label style={{ display: 'block', marginBottom: 6, fontSize: 14 }}>API密钥</label>
            <input
              className="input"
              type="password"
              value={settings.api_key}
              onChange={e => update('api_key', e.target.value)}
              placeholder="sk-..."
            />
          </div>
        )}
        <div style={{ marginBottom: 12 }}>
          <label style={{ display: 'block', marginBottom: 6, fontSize: 14 }}>模型名称</label>
          <input
            className="input"
            value={settings.model}
            onChange={e => update('model', e.target.value)}
            placeholder="qwen3.6"
          />
        </div>
        <div style={{ marginBottom: 12 }}>
          <label style={{ display: 'block', marginBottom: 6, fontSize: 14 }}>上下文窗口</label>
          <input
            className="input"
            type="number"
            value={settings.context_window}
            onChange={e => update('context_window', Number(e.target.value))}
          />
        </div>
        <div style={{ marginBottom: 16 }}>
          <label style={{ display: 'block', marginBottom: 6, fontSize: 14 }}>生成温度 (0-1)</label>
          <input
            className="input"
            type="number"
            step="0.1"
            min="0"
            max="1"
            value={settings.temperature}
            onChange={e => update('temperature', Number(e.target.value))}
          />
        </div>
      </div>

      <div className="card">
        <h3 style={{ marginBottom: 16 }}>文生图配置</h3>
        <div style={{ marginBottom: 12 }}>
          <label style={{ display: 'block', marginBottom: 6, fontSize: 14 }}>图像生成服务</label>
          <select
            className="input"
            value={settings.img_provider}
            onChange={e => update('img_provider', e.target.value)}
          >
            <option value="comfyui">ComfyUI</option>
            <option value="sdwebui">SD WebUI</option>
            <option value="none">不使用</option>
          </select>
        </div>
        <div style={{ marginBottom: 16 }}>
          <label style={{ display: 'block', marginBottom: 6, fontSize: 14 }}>服务地址</label>
          <input
            className="input"
            value={settings.img_url}
            onChange={e => update('img_url', e.target.value)}
            placeholder="http://localhost:8188"
          />
        </div>
      </div>

      <div style={{ display: 'flex', gap: 12 }}>
        <button className="btn btn-primary" onClick={handleSave}>
          {saved ? '已保存 ✓' : '保存设置'}
        </button>
        <button className="btn btn-secondary" onClick={() => setSettings(DEFAULT_SETTINGS)}>
          恢复默认
        </button>
      </div>
      <p style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: 12 }}>
        注：上述模型参数只作用于本机浏览器，不会改动服务端配置；后端的模型与凭据由
        部署环境（<code>docker-compose.prod.yml</code> / 环境变量）决定。
      </p>
    </div>
  )
}
