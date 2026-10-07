// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/CropReviewDemo.tsx）。
/**
 * 模块职责：裁剪审核的本地演示页，用内置样例数据驱动工作区并把草稿存到 localStorage。
 */

'use client'

import { useEffect, useState } from 'react'

import { CropReviewWorkspace, type CropNotice } from './CropReviewWorkspace'
import { INITIAL_DRAFT, PAGE_COUNT, isCropDraft } from './mockData'
import type { CropDraft } from './mockData'

const STORAGE_KEY = 'mathagent:crop-review-demo:v2'

interface StoredDraft {
  draft: CropDraft
  revision: number
  confirmed: boolean
}

// 演示模式把草稿存进 localStorage，刷新页面后仍能接着编辑。
function readStoredDraft(): StoredDraft | null {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<StoredDraft>
    if (!isCropDraft(parsed.draft)) return null
    return {
      draft: parsed.draft,
      revision: typeof parsed.revision === 'number' ? parsed.revision : 0,
      confirmed: parsed.confirmed === true,
    }
  } catch {
    return null
  }
}

function writeStoredDraft(stored: StoredDraft): boolean {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(stored))
    return true
  } catch {
    return false
  }
}

/** 渲染演示工作区：草稿存本地，确认后按演示语义直接标记为已确认。 */
export function CropReviewDemo() {
  const [draft, setDraft] = useState<CropDraft>(INITIAL_DRAFT)
  const [savedSnapshot, setSavedSnapshot] = useState(JSON.stringify(INITIAL_DRAFT))
  const [revision, setRevision] = useState(0)
  const [confirmed, setConfirmed] = useState(false)
  const [notice, setNotice] = useState<CropNotice | null>(null)

  useEffect(() => {
    const timer = window.setTimeout(() => {
      const stored = readStoredDraft()
      if (!stored) return
      setDraft(stored.draft)
      setSavedSnapshot(JSON.stringify(stored.draft))
      setRevision(stored.revision)
      setConfirmed(stored.confirmed)
    }, 0)
    return () => window.clearTimeout(timer)
  }, [])

  const dirty = JSON.stringify(draft) !== savedSnapshot

  function changeDraft(next: CropDraft) {
    setDraft(next)
    setConfirmed(false)
    setNotice(null)
  }

  function save() {
    const nextRevision = revision + 1
    if (!writeStoredDraft({ draft, revision: nextRevision, confirmed: false })) {
      setNotice({ kind: 'error', text: '浏览器本地保存失败，请检查存储空间或浏览器设置。' })
      return
    }
    setRevision(nextRevision)
    setSavedSnapshot(JSON.stringify(draft))
    setConfirmed(false)
    setNotice({ kind: 'success', text: `裁剪修订 v${nextRevision} 已保存在此浏览器。` })
  }

  function confirm() {
    if (dirty || revision === 0) return
    if (!writeStoredDraft({ draft, revision, confirmed: true })) {
      setNotice({ kind: 'error', text: '确认状态保存失败，请重试。' })
      return
    }
    setConfirmed(true)
    setNotice({ kind: 'success', text: `已确认修订 v${revision}。当前为前端演示，不会发起解析任务。` })
  }

  function reset() {
    if (!window.confirm('重置演示数据并删除本浏览器保存的裁剪修订？')) return
    window.localStorage.removeItem(STORAGE_KEY)
    setDraft(INITIAL_DRAFT)
    setSavedSnapshot(JSON.stringify(INITIAL_DRAFT))
    setRevision(0)
    setConfirmed(false)
    setNotice({ kind: 'success', text: '已恢复初始演示数据。' })
  }

  return (
    <CropReviewWorkspace
      draft={draft}
      pageCount={PAGE_COUNT}
      title="裁剪校对"
      badge="前端 Mock 演示"
      subtitle={`2025 高三数学模拟卷.pdf · ${PAGE_COUNT} 页 · ${draft.questions.length} 道题 · 裁剪修订 v${revision}`}
      footerNote="此页仅使用模拟试卷和浏览器本地存储，不调用后端识别。"
      notice={notice}
      dirty={dirty}
      confirmed={confirmed}
      onDraftChange={changeDraft}
      onSave={save}
      onConfirm={confirm}
      onReset={reset}
      resetLabel="重置演示"
    />
  )
}
