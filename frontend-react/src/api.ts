/**
 * 统一 API 客户端。
 *
 * 修复审查 #6：
 * - 硬编码 `http://localhost:8001/8002` 在远程 / Docker 部署时指向访问者本机；
 *   改为读取构建期 `VITE_API_BASE`（默认空串，走同源 nginx 反代）。
 * - 后端默认开启鉴权（`ENABLE_AUTH=true`），此前请求不带 `X-API-Key` 一律 401；
 *   改为自动附带（来自 `VITE_API_KEY`，可运行时用 localStorage 覆盖）。
 * - 错误信息：FastAPI 返回 `{detail: ...}` 而不是 `{error: ...}`，统一提取。
 */

export const AI_API_BASE: string =
  (import.meta.env.VITE_AI_API_BASE as string | undefined)?.replace(/\/$/, '') ?? '/api/ai'

export const NOVEL_API_BASE: string =
  (import.meta.env.VITE_NOVEL_API_BASE as string | undefined)?.replace(/\/$/, '') ?? '/api/novel'

const API_KEY_STORAGE = 'anw_api_key'

export function getApiKey(): string {
  try {
    return (
      (typeof localStorage !== 'undefined' && localStorage.getItem(API_KEY_STORAGE)) ||
      (import.meta.env.VITE_API_KEY as string | undefined) ||
      ''
    )
  } catch {
    return ''
  }
}

export function setApiKey(key: string): void {
  try {
    if (key) localStorage.setItem(API_KEY_STORAGE, key)
    else localStorage.removeItem(API_KEY_STORAGE)
  } catch {
    // 隐私模式下 localStorage 不可用，忽略
  }
}

export interface ApiResult<T = unknown> {
  ok: boolean
  status: number
  data: T
  error: string
}

function extractError(data: unknown, status: number): string {
  if (data && typeof data === 'object') {
    const record = data as Record<string, unknown>
    const detail = record.detail ?? record.error ?? record.message
    if (typeof detail === 'string' && detail.trim()) return detail
    if (detail !== undefined) {
      try {
        return JSON.stringify(detail)
      } catch {
        // fallthrough
      }
    }
  }
  return `请求失败（HTTP ${status}）`
}

export async function apiPost<T = unknown>(base: string, path: string, body: unknown): Promise<ApiResult<T>> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const key = getApiKey()
  if (key) headers['X-API-Key'] = key

  try {
    const res = await fetch(`${base}${path}`, {
      method: 'POST',
      headers,
      body: JSON.stringify(body),
    })
    let data: unknown = null
    try {
      data = await res.json()
    } catch {
      data = null
    }
    if (!res.ok) {
      return { ok: false, status: res.status, data: data as T, error: extractError(data, res.status) }
    }
    const record = (data ?? {}) as Record<string, unknown>
    if (record.success === false) {
      return { ok: false, status: res.status, data: data as T, error: extractError(data, res.status) }
    }
    return { ok: true, status: res.status, data: data as T, error: '' }
  } catch (err) {
    return { ok: false, status: 0, data: null as T, error: `请求失败: ${String(err)}` }
  }
}
