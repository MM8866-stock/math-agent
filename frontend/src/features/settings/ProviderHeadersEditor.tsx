// 模块职责：前端业务功能模块（frontend/src/features/settings/ProviderHeadersEditor.tsx）。
/**
 * 模块职责：服务商自定义请求头的键值编辑控件。
 */

'use client'

import { Plus, Trash2 } from 'lucide-react'

let nextHeaderPairSeq = 1

/** 生成稳定的本地行标识，避免编辑名称时重建 DOM 导致输入框失焦。 */
export function createHeaderPairId(): string {
  nextHeaderPairSeq += 1
  return `hdr-${nextHeaderPairSeq}`
}

/** 一条自定义请求头。 */
export interface HeaderPair {
  id: string
  key: string
  value: string
  /** 已在服务端加密保存的请求头：留空表示沿用原值，向后端发送约定掩码。 */
  preserved?: boolean
  mask?: string
}

/** 把键值对数组转成请求头对象：忽略键为空的行，保留项留空时回传约定掩码。 */
export function pairsToHeaders(pairs: HeaderPair[]) {
  return Object.fromEntries(
    pairs
      .map(({ key, value, preserved, mask }) => [
        key.trim(),
        preserved && !value ? (mask || '****') : value,
      ] as const)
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
          <h4>自定义请求头</h4>
          <p>请求头值按敏感信息加密保存；已保存项留空保持原值，输入新值即替换。</p>
        </div>
        <button
          type="button"
          disabled={disabled}
          onClick={() => onChange([...pairs, { id: createHeaderPairId(), key: '', value: '' }])}
          className="provider-icon-text-button"
        >
          <Plus size={14} aria-hidden /> 添加请求头
        </button>
      </div>
      <div className="provider-header-rows">
        {pairs.length === 0 ? <p className="provider-header-empty">未配置自定义请求头</p> : null}
        {pairs.map((pair, index) => (
          <div className="provider-header-row" key={pair.id}>
            <label>
              <span>名称</span>
              <input
                value={pair.key}
                disabled={disabled}
                placeholder="X-Client-Name"
                autoComplete="off"
                spellCheck={false}
                onChange={(event) => update(index, { key: event.target.value, preserved: false })}
              />
            </label>
            <label>
              <span>值</span>
              <input
                type="password"
                value={pair.value}
                disabled={disabled}
                placeholder={pair.preserved ? '已保存（留空保持原值）' : '请求头值'}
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
