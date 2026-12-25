import { useState, useRef } from 'react'
import { AI_API_BASE, NOVEL_API_BASE, apiPost } from '../api'

/**
 * 四个 AI 动作各自对应真实后端端点。
 *
 * 修复前的缺陷：`handleAiAction(action)` 收了 action 却**从不使用** ——
 * 「续写 / 扩写 / 润色 / 改写」发的是同一个 `POST /v1/generate/chapter`，
 * 四个按钮行为完全一致，用户点"润色"得到的是"再生成一章"。
 *
 * 现在的路由（均为后端真实存在的端点）：
 * - 续写 → ai-service `POST /v1/generate/chapter`（previous_content 接续写）
 * - 扩写 → novel-service `POST /v1/optimize/content`（optimization_type=comprehensive）
 * - 润色 → novel-service `POST /v1/optimize/content`（optimization_type=language）
 * - 改写 → novel-service `POST /v1/optimize/content`（optimization_type=plot）
 */
type AiAction = 'continue' | 'expand' | 'polish' | 'rewrite'

interface AiCall {
  base: string
  path: string
  body: Record<string, unknown>
  /** 从响应里取正文的字段名（两个端点的字段名不同） */
  pick: string
}

const ACTION_LABELS: Record<AiAction, string> = {
  continue: '续写',
  expand: '扩写',
  polish: '润色',
  rewrite: '改写',
}

function buildAiCall(action: AiAction, prompt: string, content: string): AiCall {
  // 所有动作都以「已填指令」优先，其次用正文前 200 字作为提示上下文
  const instruction = prompt.trim() || content.substring(0, 200)
  if (action === 'continue') {
    return {
      base: AI_API_BASE,
      path: '/v1/generate/chapter',
      pick: 'content',
      body: {
        novel_type: 'scifi',
        chapter_title: '续写章节',
        chapter_outline: instruction,
        previous_content: content,
        model_type: 'local',
        max_tokens: 1000,
        temperature: 0.8,
      },
    }
  }
  // 扩写/润色/改写都走内容优化：三者的 optimization_type 不同，后端真会换提示词
  const optimizationType = action === 'expand' ? 'comprehensive' : action === 'polish' ? 'language' : 'plot'
  return {
    base: NOVEL_API_BASE,
    path: '/v1/optimize/content',
    pick: 'optimized_content',
    body: {
      content,
      optimization_type: optimizationType,
      novel_type: 'scifi',
    },
  }
}

export default function Editor() {
  const [content, setContent] = useState('')
  const [aiPrompt, setAiPrompt] = useState('')
  const [aiLoading, setAiLoading] = useState(false)
  const [aiResult, setAiResult] = useState('')
  const [aiActionLabel, setAiActionLabel] = useState('')
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  // 字数直接由 content 派生，不用 state + useEffect：
  // 在 effect 里 setState 会触发级联渲染（react-hooks/set-state-in-effect 会拦）。
  const wordCount = content.replace(/\s/g, '').length

  const handleAiAction = async (action: AiAction) => {
    if (!content.trim() && action !== 'continue') {
      alert('请先输入内容')
      return
    }
    setAiLoading(true)
    setAiResult('')
    setAiActionLabel(ACTION_LABELS[action])
    try {
      const call = buildAiCall(action, aiPrompt, content)
      const res = await apiPost<Record<string, unknown>>(call.base, call.path, call.body)
      if (res.ok && res.data) {
        const text = res.data[call.pick]
        setAiResult(typeof text === 'string' ? text : `未返回预期字段 ${call.pick}`)
      } else {
        setAiResult(`${ACTION_LABELS[action]}失败: ${res.error || '未知错误'}`)
      }
    } catch (err) {
      setAiResult(`请求失败: ${err}`)
    } finally {
      setAiLoading(false)
    }
  }

  const insertAiResult = () => {
    if (aiResult) {
      // 续写是"接着写" → 追加；扩写/润色/改写是"改同一段" → 替换（追加会得到两份重复正文）
      const isAppend = aiActionLabel === '续写'
      setContent(prev => (isAppend ? prev + '\n\n' + aiResult : aiResult))
      setAiResult('')
    }
  }

  return (
    <div>
      <div className="page-header">
        <h1>写作编辑器</h1>
        <p>沉浸式写作体验，AI随时辅助创作</p>
      </div>

      <div style={{ display: 'flex', gap: 16 }}>
        {/* 编辑区 */}
        <div style={{ flex: 1 }}>
          <div className="card">
            <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 12 }}>
              <div>
                <span style={{ color: 'var(--text-secondary)', fontSize: 13 }}>
                  字数: {wordCount}
                </span>
              </div>
              <div>
                <button className="btn btn-secondary" style={{ marginRight: 8 }} onClick={() => setContent('')}>
                  清空
                </button>
                <button className="btn btn-primary" onClick={() => {
                  const blob = new Blob([content], { type: 'text/plain;charset=utf-8' })
                  const url = URL.createObjectURL(blob)
                  const a = document.createElement('a')
                  a.href = url
                  a.download = 'novel.txt'
                  a.click()
                }}>
                  导出
                </button>
              </div>
            </div>
            <textarea
              ref={textareaRef}
              className="input"
              value={content}
              onChange={e => setContent(e.target.value)}
              onKeyDown={e => {
                // 界面上写了「Ctrl+Enter 执行续写」就必须真的绑上，否则又是一条虚假承诺
                if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                  e.preventDefault()
                  if (!aiLoading) void handleAiAction('continue')
                }
              }}
              placeholder="开始你的创作..."
              style={{ minHeight: 500, fontSize: 16, lineHeight: 1.8 }}
            />
          </div>
        </div>

        {/* AI辅助面板 */}
        <div style={{ width: 320 }}>
          <div className="card">
            <h3 style={{ marginBottom: 16 }}>AI辅助</h3>
            <div style={{ marginBottom: 12 }}>
              <input
                className="input"
                value={aiPrompt}
                onChange={e => setAiPrompt(e.target.value)}
                placeholder="输入AI指令..."
              />
            </div>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 16 }}>
              <button className="btn btn-secondary" onClick={() => handleAiAction('continue')} disabled={aiLoading}>
                续写
              </button>
              <button className="btn btn-secondary" onClick={() => handleAiAction('expand')} disabled={aiLoading}>
                扩写
              </button>
              <button className="btn btn-secondary" onClick={() => handleAiAction('polish')} disabled={aiLoading}>
                润色
              </button>
              <button className="btn btn-secondary" onClick={() => handleAiAction('rewrite')} disabled={aiLoading}>
                改写
              </button>
            </div>
            {aiLoading && <p style={{ color: 'var(--text-secondary)' }}>AI 生成中…</p>}
            {aiResult && (
              <div>
                <h4 style={{ marginBottom: 8, fontSize: 14 }}>{aiActionLabel}结果</h4>
                <div style={{
                  background: 'var(--bg-dark)',
                  padding: 12,
                  borderRadius: 8,
                  fontSize: 13,
                  maxHeight: 300,
                  overflow: 'auto',
                  whiteSpace: 'pre-wrap',
                }}>
                  {aiResult}
                </div>
                <button className="btn btn-primary" style={{ marginTop: 8 }} onClick={insertAiResult}>
                  {aiActionLabel === '续写' ? '追加到正文' : '替换正文'}
                </button>
              </div>
            )}
          </div>

          <div className="card">
            <h3 style={{ marginBottom: 12 }}>快捷键</h3>
            <div style={{ fontSize: 13, color: 'var(--text-secondary)' }}>
              {/* 此前写的是 Ctrl+S 保存 / F11 全屏 —— 两者在本页面都没绑定，
                  用户按了没反应等于虚假承诺。这里只列真实可用的操作。 */}
              <p>Ctrl+Enter — 按已填指令执行「续写」</p>
              <p>导出按钮 — 下载当前正文为 novel.txt</p>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
