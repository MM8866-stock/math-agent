// 模块职责：考试编辑弹窗内的共享试卷搜索与关联选择器（frontend/src/features/learning/EditorPaperPicker.tsx）。

'use client'

import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { AlertCircle, Check, FileText, Loader2, RefreshCw, Search, Unlink, X } from 'lucide-react'
import { listPapers } from '@/lib/api/papers'
import type { PaperDto } from '@/lib/api/types'
import { useLatestRequest } from '@/lib/hooks/useLatestRequest'
import { toErrorView } from '@/lib/view-models/errors'
import styles from './LearningEditor.module.css'

interface EditorPaperPickerProps {
  paperId: string | null
  paperTitle: string | null
  disabled: boolean
  onChange: (paperId: string | null, paperTitle: string | null) => void
}

function paperMetaTags(paper: PaperDto): string[] {
  const tags: string[] = []
  if (paper.subject) tags.push(paper.subject)
  if (paper.grade) tags.push(paper.grade)
  if (paper.exam_year) tags.push(`${paper.exam_year}年`)
  if (paper.exam_type) tags.push(paper.exam_type)
  if (typeof paper.question_count === 'number' && paper.question_count > 0) {
    tags.push(`${paper.question_count} 题`)
  }
  return tags
}

export function EditorPaperPicker({
  paperId,
  paperTitle,
  disabled,
  onChange,
}: EditorPaperPickerProps) {
  const inputId = useId()
  const listId = useId()
  const latest = useLatestRequest()
  const timerRef = useRef<number | null>(null)
  const searchInputRef = useRef<HTMLInputElement>(null)

  const [panelOpen, setPanelOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [items, setItems] = useState<PaperDto[]>([])
  const [total, setTotal] = useState(0)
  const [loadedOnce, setLoadedOnce] = useState(false)

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current)
      timerRef.current = null
    }
  }, [])

  useEffect(() => {
    return () => {
      clearTimer()
      latest.invalidate()
    }
  }, [clearTimer, latest])

  const runSearch = useCallback(async (keyword: string) => {
    clearTimer()
    const request = latest.next()
    setLoading(true)
    setError(null)
    try {
      const trimmed = keyword.trim()
      const response = await listPapers({
        q: trimmed === '' ? undefined : trimmed,
        page: 1,
        page_size: 10,
      })
      if (!request.isCurrent()) return
      setItems(Array.isArray(response.items) ? response.items : [])
      setTotal(typeof response.total === 'number' ? response.total : 0)
      setLoadedOnce(true)
    } catch (cause) {
      if (!request.isCurrent()) return
      setError(toErrorView(cause).message)
    } finally {
      if (request.isCurrent()) {
        setLoading(false)
      }
    }
  }, [clearTimer, latest])

  const openPanel = useCallback((focusInput = false) => {
    if (disabled) return
    setPanelOpen(true)
    if (!loadedOnce && !loading) {
      void runSearch(query)
    }
    if (focusInput) {
      window.requestAnimationFrame(() => {
        searchInputRef.current?.focus()
      })
    }
  }, [disabled, loadedOnce, loading, query, runSearch])

  const closePanel = useCallback(() => {
    clearTimer()
    latest.invalidate()
    setLoading(false)
    setPanelOpen(false)
  }, [clearTimer, latest])

  const handleQueryChange = (next: string) => {
    latest.invalidate()
    setLoadedOnce(false)
    setLoading(true)
    setQuery(next)
    setPanelOpen(true)
    clearTimer()
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null
      void runSearch(next)
    }, 280)
  }

  const handleSelect = (paper: PaperDto) => {
    if (disabled || loading) return
    onChange(paper.id, paper.paper_title)
    closePanel()
  }

  const handleUnlink = () => {
    if (disabled) return
    onChange(null, null)
  }

  const displayTitle = paperTitle?.trim() || '已关联共享试卷'

  return (
    <div
      className={styles.paperPicker}
      onKeyDown={(event) => {
        if (event.key === 'Escape' && panelOpen) {
          event.preventDefault()
          event.stopPropagation()
          closePanel()
          searchInputRef.current?.focus()
        }
      }}
    >
      {paperId ? (
        <div className={styles.selectedPaperCard}>
          <div className={styles.selectedPaperInfo}>
            <FileText size={16} className={styles.selectedPaperIcon} aria-hidden="true" />
            <div className={styles.selectedPaperText}>
              <p className={styles.selectedPaperTitle} title={displayTitle}>
                {displayTitle}
              </p>
              <p className={styles.selectedPaperMeta}>
                已关联共享试卷{paperTitle?.trim() ? '' : `（编号 ${paperId}）`}
              </p>
            </div>
          </div>
          <div className={styles.selectedPaperActions}>
            <button
              type="button"
              disabled={disabled}
              className={styles.subtleButton}
              onClick={() => openPanel(true)}
            >
              更换
            </button>
            <button
              type="button"
              disabled={disabled}
              className={styles.subtleButton}
              onClick={handleUnlink}
              aria-label="取消关联共享试卷"
            >
              <Unlink size={13} aria-hidden="true" />
              取消关联
            </button>
          </div>
        </div>
      ) : null}

      <div className={styles.paperSearchRow}>
        <div className={styles.paperSearchInputWrap}>
          <Search size={15} className={styles.paperSearchIcon} aria-hidden="true" />
          <input
            ref={searchInputRef}
            id={inputId}
            type="search"
            disabled={disabled}
            value={query}
            onChange={(event) => handleQueryChange(event.target.value)}
            onFocus={() => {
              if (!panelOpen && !paperId) {
                openPanel(false)
              }
            }}
            onKeyDown={(event) => {
              if (event.key === 'Enter') {
                event.preventDefault()
                setPanelOpen(true)
                void runSearch(query)
              }
            }}
            placeholder={paperId ? '搜索其他共享试卷以替换…' : '输入标题关键词搜索共享试卷（选填）…'}
            aria-label="搜索共享试卷"
            className={`${styles.input} ${styles.paperSearchInput}`}
          />
        </div>
        <button
          type="button"
          disabled={disabled || loading}
          aria-expanded={panelOpen}
          aria-controls={panelOpen ? listId : undefined}
          className={`${styles.button} ${styles.buttonSecondary}`}
          onClick={() => {
            setPanelOpen(true)
            void runSearch(query)
          }}
        >
          {loading ? <Loader2 size={14} className={styles.spin} aria-hidden="true" /> : <Search size={14} aria-hidden="true" />}
          搜索试卷
        </button>
        {panelOpen ? (
          <button
            type="button"
            disabled={disabled}
            className={styles.subtleButton}
            onClick={closePanel}
            aria-label="收起试卷搜索结果"
          >
            <X size={14} aria-hidden="true" />
            收起
          </button>
        ) : null}
      </div>

      {panelOpen ? (
        <div id={listId} className={styles.paperResultsBox}>
          {loading ? (
            <div className={styles.paperStatusRow} role="status">
              <span className={styles.paperStatusLeft}>
                <Loader2 size={15} className={styles.spin} aria-hidden="true" />
                正在搜索共享试卷…
              </span>
            </div>
          ) : error ? (
            <div className={`${styles.paperStatusRow} ${styles.paperErrorRow}`} role="alert">
              <span className={styles.paperStatusLeft}>
                <AlertCircle size={15} aria-hidden="true" />
                <span>试卷检索失败：{error}</span>
              </span>
              <button
                type="button"
                disabled={disabled || loading}
                className={styles.subtleButton}
                onClick={() => void runSearch(query)}
              >
                <RefreshCw size={13} aria-hidden="true" />
                重试
              </button>
            </div>
          ) : items.length === 0 ? (
            <div className={styles.paperStatusRow} role="status">
              <span>
                {query.trim()
                  ? `未找到包含「${query.trim()}」的共享试卷，可换个关键词重试。`
                  : '当前试卷库暂无可关联的共享试卷。'}
              </span>
            </div>
          ) : (
            <>
              <ul className={styles.paperResultsList} aria-label="共享试卷搜索结果">
                {items.map((paper) => {
                  const selected = paper.id === paperId
                  const tags = paperMetaTags(paper)
                  return (
                    <li key={paper.id}>
                      <button
                        type="button"
                        disabled={disabled}
                        className={`${styles.paperResultItem} ${selected ? styles.paperResultItemSelected : ''}`}
                        onClick={() => handleSelect(paper)}
                        aria-pressed={selected}
                      >
                        <span className={styles.paperResultBody}>
                          <span className={styles.paperResultTitle} title={paper.paper_title}>
                            {paper.paper_title}
                          </span>
                          {tags.length > 0 ? (
                            <span className={styles.paperResultTags}>
                              {tags.map((tag) => (
                                <span key={tag} className={styles.paperResultTag}>
                                  {tag}
                                </span>
                              ))}
                            </span>
                          ) : null}
                        </span>
                        {selected ? (
                          <span className={styles.kindBadge}>
                            <Check size={12} aria-hidden="true" />
                            已关联
                          </span>
                        ) : null}
                      </button>
                    </li>
                  )
                })}
              </ul>
              <div className={styles.paperResultFooter}>
                <span>
                  {`显示前 ${items.length} 条${total > items.length ? `（共匹配 ${total} 份，可输入更具体关键词缩小范围）` : `（共 ${total} 份）`}`}
                </span>
                <button
                  type="button"
                  disabled={disabled}
                  className={styles.subtleButton}
                  onClick={closePanel}
                >
                  关闭列表
                </button>
              </div>
            </>
          )}
        </div>
      ) : null}
    </div>
  )
}
