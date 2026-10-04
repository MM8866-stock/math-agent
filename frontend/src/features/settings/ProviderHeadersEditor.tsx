// 模块职责：前端业务功能模块（frontend/src/features/settings/ProviderHeadersEditor.tsx）。
/**
 * 模块职责：服务商自定义请求头的键值编辑控件。
 */

'use client'

import { Plus, Trash2 } from 'lucide-react'

/** 一条自定义请求头。 */
export interface HeaderPair {
  key: string
  value: string
}

/** 把键值对数组转成请求头对象：忽略键为空的行，并去掉键的首尾空格。 */
export function pairsToHeaders(pairs: HeaderPair[]) {
  return Object.fromEntries(
    pairs
      .map(({ key, value }) => [key.trim(), value] as const)
      .filter(([key]) => key.length > 0),
  )
}

/** 渲染自定义请求头列表，支持增行、改值与删行。 */
export function ProviderHeadersEditor({
  pairs,
  disabled = false,
  onChange,
}: {
  pairs: HeaderPair[]
  disabled?: boolean
  onChange: (pairs: HeaderPair[]) => void
}) {
  const update = (index: number, patch: Partial<HeaderPair>) => {
    onChange(pairs.map((pair, current) => current === index ? { ...pair, ...patch } : pair))
  }

  return (
    <section className="provider-header-editor" aria-label="自定义请求头">
      <div className="provider-header-editor-head">
        <div>
          <h5>自定义请求头</h5>
          <p>请求头值按敏感信息加密保存；已保存值仅显示为 ****。</p>
        </div>
        <button
          type="button"
          disabled={disabled}
          onClick={() => onChange([...pairs, { key: '', value: '' }])}
          className="provider-icon-text-button"
        >
          <Plus size={14} aria-hidden /> 添加请求头
        </button>
      </div>
      <div className="provider-header-rows">
        {pairs.length === 0 ? <p className="provider-header-empty">未配置自定义请求头</p> : null}
        {pairs.map((pair, index) => (
          <div className="provider-header-row" key={`${index}:${pair.key}`}>
            <label>
              <span>名称</span>
              <input
                value={pair.key}
                disabled={disabled}
                placeholder="X-Client-Name"
                autoComplete="off"
                spellCheck={false}
                onChange={(event) => update(index, { key: event.target.value })}
              />
            </label>
            <label>
              <span>值</span>
              <input
                type="password"
                value={pair.value}
                disabled={disabled}
                placeholder="请求头值"
                autoComplete="new-password"
                spellCheck={false}
                onChange={(event) => update(index, { value: event.target.value })}
              />
            </label>
            <button
              type="button"
              title="删除请求头"
              aria-label="删除请求头"
              disabled={disabled}
              onClick={() => onChange(pairs.filter((_, current) => current !== index))}
              className="provider-icon-button"
            >
              <Trash2 size={15} aria-hidden />
            </button>
          </div>
        ))}
      </div>
    </section>
  )
}
