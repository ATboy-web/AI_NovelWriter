import { useState } from 'react'
import { AI_API_BASE, NOVEL_API_BASE, apiPost } from '../api'

/**
 * 快速操作 = 四个真实端点的入口。
 *
 * 修复前：这 4 个按钮**没有任何 onClick** —— 点了毫无反应，
 * 是"看起来能用的死按钮"（用户会以为功能坏了）。
 * 现在每个按钮都发一个后端真实存在的请求，并把结果显示在下方。
 */
type QuickAction = 'scene' | 'dialogue' | 'outline' | 'style'

const QUICK_ACTIONS: { id: QuickAction; label: string }[] = [
  { id: 'scene', label: 'AI生成场景描写' },
  { id: 'dialogue', label: 'AI生成对话' },
  { id: 'outline', label: 'AI生成大纲' },
  { id: 'style', label: 'AI风格分析' },
]

const TOOL_CATEGORIES = [
  {
    id: 'elements', name: '元素库', icon: '📦',
    items: ['重生复仇', '系统激活', '被退婚', '意外传承', '废柴逆袭', '隐世高手', '退婚流', '赘婿逆袭']
  },
  {
    id: 'bridges', name: '桥段库', icon: '🌉',
    items: ['英雄救美', '误会分离', '真相大白', '绝境逢生', '师徒传承', '生死对决', '重逢时刻', '身份揭秘']
  },
  {
    id: 'descriptions', name: '描写库', icon: '✍️',
    items: ['外貌描写', '环境描写', '战斗描写', '情感描写', '美食描写', '建筑描写', '天气描写', '心理描写']
  },
  {
    id: 'dialogue', name: '对话推演', icon: '💬',
    items: ['正面对话', '暗中交锋', '情感交流', '谈判博弈', '审讯对话', '告别场景', '告白场景', '争吵场景']
  },
  {
    id: 'storyflow', name: '故事流', icon: '📖',
    items: ['正向推演', '反向推演', '分支推演', '冲突升级', '多线并行', '伏笔回收', '节奏控制', '高潮设计']
  },
  {
    id: 'style', name: '风格转换', icon: '🎨',
    items: ['文学风格', '通俗风格', '古典风格', '现代风格', '幽默风格', '严肃风格', '浪漫风格', '黑暗风格']
  },
]

export default function Tools() {
  const [activeCategory, setActiveCategory] = useState('elements')
  const [searchQuery, setSearchQuery] = useState('')
  const [customItems, setCustomItems] = useState<Record<string, string[]>>({})
  const [newItem, setNewItem] = useState('')
  const [quickLoading, setQuickLoading] = useState<QuickAction | null>(null)
  const [quickResult, setQuickResult] = useState('')
  const [quickTitle, setQuickTitle] = useState('')

  const currentCategory = TOOL_CATEGORIES.find(c => c.id === activeCategory)
  const allItems = [
    ...(currentCategory?.items || []),
    ...(customItems[activeCategory] || []),
  ].filter(item => !searchQuery || item.includes(searchQuery))

  const addCustomItem = () => {
    if (!newItem.trim()) return
    setCustomItems(prev => ({
      ...prev,
      [activeCategory]: [...(prev[activeCategory] || []), newItem.trim()],
    }))
    setNewItem('')
  }

  const removeCustomItem = (category: string, index: number) => {
    setCustomItems(prev => ({
      ...prev,
      [category]: (prev[category] || []).filter((_, i) => i !== index),
    }))
  }

  const runQuickAction = async (action: QuickAction) => {
    setQuickLoading(action)
    setQuickResult('')
    setQuickTitle(QUICK_ACTIONS.find(a => a.id === action)?.label || '')
    // 用当前选中的条目当种子，把这个页面的"素材"真正喂给端點
    const seed = allItems[0] || currentCategory?.items[0] || ''
    try {
      let res
      if (action === 'scene') {
        // novel-service 场景描写：POST /v1/description/scene（要求 scene_type + elements 数组）
        res = await apiPost<Record<string, unknown>>(NOVEL_API_BASE, '/v1/description/scene', {
          scene_type: currentCategory?.name || '场景',
          elements: allItems.slice(0, 6),
          mood: 'dramatic',
        })
      } else if (action === 'dialogue') {
        // novel-service 对话推演：POST /v1/dialogue/generate
        res = await apiPost<Record<string, unknown>>(NOVEL_API_BASE, '/v1/dialogue/generate', {
          characters: ['主角', '对手'],
          scenario: `${currentCategory?.name || '对话'}：${seed}`,
          dialogue_type: 'confrontation',
          rounds: 4,
        })
      } else if (action === 'outline') {
        // ai-service 大纲生成：POST /api/ai/v1/generate/outline（AI_API_BASE 已含 /v1）
        res = await apiPost<Record<string, unknown>>(AI_API_BASE, '/v1/generate/outline', {
          novel_type: 'scifi',
          title: seed || '未命名作品',
          synopsis: allItems.join(' / ').slice(0, 500),
          chapter_count: 10,
        })
      } else {
        // novel-service 风格分析：POST /v1/analyze/style
        res = await apiPost<Record<string, unknown>>(NOVEL_API_BASE, '/v1/analyze/style', {
          content: allItems.join(' / ') || seed,
          novel_type: 'scifi',
        })
      }
      if (res.ok && res.data) {
        setQuickResult(JSON.stringify(res.data, null, 2))
      } else {
        setQuickResult(`执行失败: ${res.error || '未知错误'}`)
      }
    } catch (err) {
      setQuickResult(`请求失败: ${err}`)
    } finally {
      setQuickLoading(null)
    }
  }

  return (
    <div>
      <div className="page-header">
        <h1>创作工具</h1>
        <p>丰富的创作素材和工具，助你灵感爆发</p>
      </div>

      <div style={{ display: 'flex', gap: 16 }}>
        {/* 分类列表 */}
        <div style={{ width: 200 }}>
          <div className="card">
            <h3 style={{ marginBottom: 12 }}>工具分类</h3>
            {TOOL_CATEGORIES.map(cat => (
              <div
                key={cat.id}
                style={{
                  padding: '10px 12px',
                  cursor: 'pointer',
                  borderRadius: 8,
                  marginBottom: 4,
                  background: activeCategory === cat.id ? 'rgba(99,102,241,0.15)' : 'transparent',
                  color: activeCategory === cat.id ? 'var(--accent-light)' : 'var(--text-secondary)',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                }}
                onClick={() => setActiveCategory(cat.id)}
              >
                <span>{cat.icon}</span>
                <span>{cat.name}</span>
              </div>
            ))}
          </div>
        </div>

        {/* 内容区 */}
        <div style={{ flex: 1 }}>
          <div className="card">
            <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 16 }}>
              <h3>{currentCategory?.icon} {currentCategory?.name}</h3>
              <input
                className="input"
                value={searchQuery}
                onChange={e => setSearchQuery(e.target.value)}
                placeholder="搜索..."
                style={{ width: 200 }}
              />
            </div>

            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 16 }}>
              {allItems.map((item, i) => {
                const isCustom = (customItems[activeCategory] || []).includes(item)
                return (
                  <span key={i} className="tag" style={{ cursor: 'pointer' }}>
                    {item}
                    {isCustom && (
                      <span
                        style={{ marginLeft: 6, color: 'var(--error)' }}
                        onClick={() => removeCustomItem(activeCategory, (customItems[activeCategory] || []).indexOf(item))}
                      >
                        ×
                      </span>
                    )}
                  </span>
                )
              })}
            </div>

            <div style={{ display: 'flex', gap: 8 }}>
              <input
                className="input"
                value={newItem}
                onChange={e => setNewItem(e.target.value)}
                placeholder="添加自定义内容..."
                style={{ flex: 1 }}
                onKeyDown={e => e.key === 'Enter' && addCustomItem()}
              />
              <button className="btn btn-primary" onClick={addCustomItem}>添加</button>
            </div>
          </div>

          <div className="card">
            <h3 style={{ marginBottom: 12 }}>快速操作</h3>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
              {QUICK_ACTIONS.map(a => (
                <button
                  key={a.id}
                  className="btn btn-secondary"
                  onClick={() => void runQuickAction(a.id)}
                  disabled={quickLoading !== null}
                >
                  {quickLoading === a.id ? `${a.label}…` : a.label}
                </button>
              ))}
            </div>
            {quickResult && (
              <div style={{ marginTop: 12 }}>
                <h4 style={{ marginBottom: 8, fontSize: 14 }}>{quickTitle} · 结果</h4>
                <pre style={{
                  background: 'var(--bg-dark)',
                  padding: 12,
                  borderRadius: 8,
                  fontSize: 13,
                  maxHeight: 280,
                  overflow: 'auto',
                }}>
                  {quickResult}
                </pre>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
