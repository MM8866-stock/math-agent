// 模块职责：前端业务功能模块（frontend/src/features/settings/PriceDialog.tsx）。
/**
 * 模块职责：模型单价设置弹窗，校验输入/输出单价并可选为此前未定价的调用补算费用。
 */

'use client'

import { useEffect, useId, useRef, useState } from 'react'

import {
  updateModelPrice,
  type ModelPriceResultDto,
  type ModelUsageModelDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'


const MAX_PRICE_YUAN = 1000
const PRICE_PATTERN = /^\d+(\.\d{1,6})?$/

/** 把界面上的价格文本校验成后端要的十进制字符串；空字符串表示未定价。 */
function normalizePrice(raw: string): { value: string | null; error: string | null } {
  const text = raw.trim()
  if (text === '') return { value: null, error: null }
  if (!PRICE_PATTERN.test(text)) {
    return { value: null, error: '单价只能是数字，最多 6 位小数。' }
  }
  if (Number(text) > MAX_PRICE_YUAN) {
    return { value: null, error: `单价不能超过 ${MAX_PRICE_YUAN} 元 / 百万 token。` }
  }
  return { value: text, error: null }
}

interface PriceDialogProps {
  model: ModelUsageModelDto
  onClose: () => void
  onSaved: (result: ModelPriceResultDto) => void
}

/** 渲染单价设置弹窗；改价只影响之后的调用，勾选补算才回填历史未定价记录。 */
export function PriceDialog({ model, onClose, onSaved }: PriceDialogProps) {
  const titleId = useId()
  const [inputPrice, setInputPrice] = useState(model.input_price ?? '')
  const [outputPrice, setOutputPrice] = useState(model.output_price ?? '')
  const [backfill, setBackfill] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const firstFieldRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    firstFieldRef.current?.focus()
  }, [])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !saving) onClose()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [onClose, saving])

  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const input = normalizePrice(inputPrice)
    const output = normalizePrice(outputPrice)
    if (input.error || output.error) {
      setError(input.error ?? output.error)
      return
    }
    if ((input.value === null) !== (output.value === null)) {
      setError('输入与输出单价要同时填写，或同时留空表示未定价。')
      return
    }
    setSaving(true)
    setError(null)
    try {
      const result = await updateModelPrice(model.provider_model_id ?? '', {
        input_price: input.value,
        output_price: output.value,
        backfill_unpriced: backfill,
      })
      onSaved(result)
    } catch (saveError) {
      setError(toErrorView(saveError).message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/30 p-4"
      role="presentation"
      onMouseDown={(event) => { if (event.target === event.currentTarget && !saving) onClose() }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="w-full max-w-md rounded-xl bg-white p-5 shadow-xl"
      >
        <h2 id={titleId} className="text-base font-semibold text-slate-950">
          设置单价 · {model.model}
        </h2>
        <p className="mt-1 text-sm text-slate-600">
          单位：元 / 百万 token；留空表示未定价。改价只影响之后的调用，已有费用不变。
        </p>

        <form className="mt-4 space-y-3" onSubmit={submit}>
          <label className="block text-sm text-slate-700">
            输入单价
            <input
              ref={firstFieldRef}
              type="text"
              inputMode="decimal"
              value={inputPrice}
              onChange={(event) => setInputPrice(event.target.value)}
              placeholder="例如 1.00"
              className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-950"
            />
          </label>
          <label className="block text-sm text-slate-700">
            输出单价
            <input
              type="text"
              inputMode="decimal"
              value={outputPrice}
              onChange={(event) => setOutputPrice(event.target.value)}
              placeholder="例如 4.00"
              className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-950"
            />
          </label>
          <label className="flex items-center gap-2 text-sm text-slate-700">
            <input
              type="checkbox"
              checked={backfill}
              onChange={(event) => setBackfill(event.target.checked)}
              className="size-4 rounded border-slate-300 text-slate-950 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-950"
            />
            为此前未定价的调用补算费用
          </label>

          {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}

          <div className="flex justify-end gap-2 pt-1">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-950"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={saving}
              className="rounded-lg bg-slate-950 px-3 py-2 text-sm font-medium text-white disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-950"
            >
              {saving ? '保存中…' : '保存'}
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
