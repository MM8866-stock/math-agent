'use client'

/**
 * 服务选择器：与 PI-Desktop 的 ServicePicker 同一套交互。
 *
 * 原生 select 无法搜索与高亮，这里用“触发按钮 + 搜索框 + 扁平列表”：
 * 列表只过滤本地预设，不发网络请求；支持上下键与回车选择。
 */

import { useEffect, useMemo, useRef, useState } from 'react'

import { CUSTOM_SERVICE, NAMED_ENDPOINT_PRESETS, endpointHost } from './providerPresets'

interface ServiceOption {
  id: string
  label: string
  haystack: string
}

interface ServicePickerProps {
  value: string
  disabled?: boolean
  onChange: (next: string) => void
}

export function ServicePicker({ value, disabled = false, onChange }: ServicePickerProps) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [activeId, setActiveId] = useState(value || CUSTOM_SERVICE)
  const containerRef = useRef<HTMLDivElement>(null)
  const searchRef = useRef<HTMLInputElement>(null)

  const options = useMemo<ServiceOption[]>(() => {
    const custom: ServiceOption = {
      id: CUSTOM_SERVICE,
      label: '自定义服务',
      haystack: '自定义服务 custom 自定义 兼容网关',
    }
    const named = NAMED_ENDPOINT_PRESETS.map((preset) => ({
      id: preset.id,
      label: preset.name,
      haystack: `${preset.name} ${preset.id} ${preset.providerType} ${
        preset.aliases?.join(' ') ?? ''
      } ${preset.baseUrl} ${endpointHost(preset.baseUrl)}`.toLowerCase(),
    }))
    return [custom, ...named]
  }, [])

  const visible = useMemo(() => {
    const needle = query.trim().toLowerCase()
    if (!needle) return options
    return options.filter((option) => option.haystack.includes(needle))
  }, [options, query])

  const selected = options.find((option) => option.id === value)

  useEffect(() => {
    if (!open) return
    searchRef.current?.focus()
  }, [open])

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: MouseEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) setOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  const choose = (id: string) => {
    onChange(id)
    setQuery('')
    setOpen(false)
  }

  const moveActive = (delta: number) => {
    if (!visible.length) return
    const index = visible.findIndex((option) => option.id === activeId)
    const next =
      index === -1
        ? delta > 0
          ? 0
          : visible.length - 1
        : (index + delta + visible.length) % visible.length
    setActiveId(visible[next]?.id ?? '')
  }

  return (
    <div ref={containerRef} className="relative">
      <button
        type="button"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => {
          setQuery('')
          setActiveId(value || CUSTOM_SERVICE)
          setOpen((current) => !current)
        }}
        className={`flex w-full items-center justify-between gap-2 rounded-lg border border-slate-300 bg-white px-3 py-2 text-left text-sm font-normal disabled:opacity-50 ${selected ? '' : 'text-slate-400'}`}
      >
        <span className="truncate">{selected?.label ?? '选择服务'}</span>
        <span aria-hidden="true" className="text-slate-400">▾</span>
      </button>
      {open ? (
        <div className="absolute z-10 mt-1 w-full overflow-hidden rounded-lg border border-slate-300 bg-white shadow-lg">
          <div className="border-b border-slate-200 p-2">
            <input
              ref={searchRef}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="搜索服务"
              aria-label="搜索服务"
              autoComplete="off"
              className="w-full rounded-md border border-slate-300 px-2 py-1.5 text-sm"
              onKeyDown={(event) => {
                if (event.key === 'ArrowDown') {
                  event.preventDefault()
                  moveActive(1)
                } else if (event.key === 'ArrowUp') {
                  event.preventDefault()
                  moveActive(-1)
                } else if (event.key === 'Enter') {
                  event.preventDefault()
                  if (activeId) choose(activeId)
                }
              }}
            />
          </div>
          <div className="max-h-64 overflow-y-auto">
            {visible.length === 0 ? (
              <p className="px-3 py-6 text-center text-sm text-slate-500">没有匹配的服务</p>
            ) : (
              <ul role="listbox" aria-label="服务列表">
                {visible.map((option) => {
                  const isCurrent = option.id === value
                  const isActive = option.id === activeId
                  const preset = NAMED_ENDPOINT_PRESETS.find((item) => item.id === option.id)
                  return (
                    <li key={option.id}>
                      <button
                        type="button"
                        role="option"
                        aria-selected={isCurrent}
                        onMouseEnter={() => setActiveId(option.id)}
                        onClick={() => choose(option.id)}
                        className={`flex w-full flex-col items-start gap-0.5 px-3 py-2 text-left text-sm ${isActive ? 'bg-slate-100' : ''}`}
                      >
                        <span className={`truncate font-medium ${isCurrent ? 'text-slate-950' : 'text-slate-800'}`}>
                          {isCurrent ? '✓ ' : ''}
                          {option.label}
                        </span>
                        {preset ? (
                          <span className="truncate text-xs text-slate-500">{endpointHost(preset.baseUrl)}</span>
                        ) : null}
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
          </div>
        </div>
      ) : null}
    </div>
  )
}
