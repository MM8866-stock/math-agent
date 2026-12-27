// 模块职责：教师端微信多图批量归档表单（支持标注试题/答题卡/补充页、卷面日期推定、完整度标识与永久留存原图）。

'use client'

import { Images, Loader2, Trash2, UploadCloud } from 'lucide-react'
import { useRef, useState } from 'react'
import { toast } from 'sonner'

import {
  createArchiveGrading,
  type Completeness,
  type GradingRun,
  type PageRole,
} from '@/lib/api/learningGrading'

import { localDate } from './analysis'
import styles from './Grading.module.css'
import { formatFileSize, gradingErrorMessage } from './GradingTypes'

interface ArchivePhoto {
  file: File
  role: PageRole
}

export interface MultiPhotoArchiveCardProps {
  studentId: string
  studentName: string
  disabled: boolean
  onCreated: (run: GradingRun, studentId: string) => void
  onBusyChange: (busy: boolean) => void
}

export function MultiPhotoArchiveCard({
  studentId,
  studentName,
  disabled,
  onCreated,
  onBusyChange,
}: MultiPhotoArchiveCardProps) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [photos, setPhotos] = useState<ArchivePhoto[]>([])
  const [title, setTitle] = useState('')
  const [workDate, setWorkDate] = useState(() => localDate())
  const [kind, setKind] = useState<'test' | 'homework'>('test')
  const [completeness, setCompleteness] = useState<Completeness>('complete')
  const [dateEstimated, setDateEstimated] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const locked = disabled || submitting

  function handleAddFiles(files: FileList | null) {
    if (!files || files.length === 0) return
    const incoming = Array.from(files).filter((f) => f.type.startsWith('image/') || /\.(jpe?g|png)$/i.test(f.name))
    if (inputRef.current) inputRef.current.value = ''
    setPhotos((prev) => {
      const merged = [...prev, ...incoming.map((file) => ({ file, role: 'question' as PageRole }))]
      return merged.slice(0, 24)
    })
    setError(null)
  }

  async function handleSubmit() {
    if (locked || photos.length === 0) return
    setSubmitting(true)
    setError(null)
    onBusyChange(true)
    try {
      const run = await createArchiveGrading(studentId, {
        files: photos.map((p) => p.file),
        pageRoles: photos.map((p) => p.role),
        kind,
        workDate,
        title: title.trim() || undefined,
        completeness,
        dateEstimated,
      })
      toast.success(`已归档 ${photos.length} 张原图至「${studentName}」档案，可随时补传答题卡或开始批改`)
      setPhotos([])
      setTitle('')
      onCreated(run, studentId)
    } catch (err) {
      setError(gradingErrorMessage(err, '多图归档失败，请检查图片格式与大小后重试。'))
    } finally {
      setSubmitting(false)
      onBusyChange(false)
    }
  }

  return (
    <section className={styles.card} aria-label="微信多图归档与合场上传">
      <div className={styles.cardHeader}>
        <div className={styles.cardTitleWrap}>
          <span className={styles.stepBadge} style={{ background: '#2f5d8a' }}>
            <Images size={13} aria-hidden />
          </span>
          <h3 className={styles.cardTitle}>微信多图批量归档 / 跨日合场（永久留存原图）</h3>
        </div>
        <span className={styles.mutedText}>先存试题，出分后再补传答题卡</span>
      </div>

      <div style={{ display: 'grid', gap: 10, gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))' }}>
        <label className={styles.fieldLabel} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          <span>试卷 / 作业名称</span>
          <input
            type="text"
            maxLength={120}
            disabled={locked}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="例如：杨浦区高三模拟调研"
            className={styles.input}
          />
        </label>
        <label className={styles.fieldLabel} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          <span>卷面日期</span>
          <input
            type="date"
            disabled={locked}
            value={workDate}
            onChange={(e) => setWorkDate(e.target.value)}
            className={styles.input}
          />
        </label>
        <label className={styles.fieldLabel} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          <span>类型</span>
          <select
            disabled={locked}
            value={kind}
            onChange={(e) => setKind(e.target.value as 'test' | 'homework')}
            className={styles.input}
          >
            <option value="test">阶段测试 / 模考</option>
            <option value="homework">日常作业 / 练习</option>
          </select>
        </label>
        <label className={styles.fieldLabel} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          <span>完整度</span>
          <select
            disabled={locked}
            value={completeness}
            onChange={(e) => setCompleteness(e.target.value as Completeness)}
            className={styles.input}
          >
            <option value="complete">完整核分卷（计入曲线与矩阵）</option>
            <option value="partial_reference">局部参考卷（单列参考不进曲线）</option>
          </select>
        </label>
      </div>

      <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12.5, cursor: 'pointer' }}>
        <input
          type="checkbox"
          disabled={locked}
          checked={dateEstimated}
          onChange={(e) => setDateEstimated(e.target.checked)}
        />
        卷面无明确日期（当前日期取自图片时间，标记为“日期推定”）
      </label>

      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 10 }}>
        <button
          type="button"
          className={styles.secondaryBtn}
          disabled={locked}
          onClick={() => inputRef.current?.click()}
        >
          <UploadCloud size={14} aria-hidden />
          选择多张微信图片（最多 24 张）
        </button>
        <input
          ref={inputRef}
          type="file"
          accept="image/jpeg,image/png,.jpg,.jpeg,.png"
          multiple
          hidden
          onChange={(e) => handleAddFiles(e.target.files)}
        />
        <span className={styles.mutedText}>已选 {photos.length} 张</span>
      </div>

      {photos.length > 0 && (
        <ul style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column', gap: 6 }}>
          {photos.map((item, idx) => (
            <li
              key={`${item.file.name}-${idx}`}
              style={{
                display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between',
                gap: 8, padding: '7px 10px', border: '1px solid #ebe5dc', borderRadius: 10, background: '#faf8f4',
                fontSize: 12.5,
              }}
            >
              <span>
                <strong>第 {idx + 1} 页</strong> · {item.file.name}（{formatFileSize(item.file.size)}）
              </span>
              <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                <select
                  aria-label={`第 ${idx + 1} 页角色`}
                  value={item.role}
                  disabled={locked}
                  onChange={(e) => {
                    const nextRole = e.target.value as PageRole
                    setPhotos((prev) => prev.map((row, i) => (i === idx ? { ...row, role: nextRole } : row)))
                  }}
                  className={styles.input}
                  style={{ width: 'auto', padding: '3px 8px', fontSize: 12 }}
                >
                  <option value="question">试题页</option>
                  <option value="answer">答题卡页</option>
                  <option value="extra">补充演算页</option>
                </select>
                <button
                  type="button"
                  className={styles.ghostBtn}
                  disabled={locked}
                  aria-label={`移除第 ${idx + 1} 页`}
                  onClick={() => setPhotos((prev) => prev.filter((_, i) => i !== idx))}
                >
                  <Trash2 size={13} aria-hidden />
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}

      {error && <p role="alert" style={{ margin: 0, fontSize: 12.5, color: '#c94736' }}>{error}</p>}

      <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
        <button
          type="button"
          className={styles.primaryBtn}
          disabled={locked || photos.length === 0}
          onClick={() => void handleSubmit()}
        >
          {submitting ? <Loader2 size={14} className={styles.spin} aria-hidden /> : <Images size={14} aria-hidden />}
          {submitting ? '正在归档原图…' : `归档 ${photos.length} 张原图（不立即计费）`}
        </button>
      </div>
    </section>
  )
}
