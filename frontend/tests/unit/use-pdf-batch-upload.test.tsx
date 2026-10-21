import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { uploadPdf } from '@/lib/api'
import type { FileImportDto, LocalPdfMetadata } from '@/lib/api'
import { usePdfBatchUpload } from '@/features/imports/usePdfBatchUpload'
import { pdfUploadLimits } from '../msw/handlers'

vi.mock('@/lib/api', () => ({ uploadPdf: vi.fn() }))
const upload = vi.mocked(uploadPdf)
const metadata: LocalPdfMetadata = {
  subject: 'math', source_edition: 'annotated', recognition_mode: 'mineru',
  pipeline_version: 'mineru-region-v1', review_mode: 'automatic',
}
function pdf(name: string, path?: string) {
  const file = new File(['%PDF-test'], name, { type: 'application/pdf' })
  if (path) Object.defineProperty(file, 'webkitRelativePath', { value: path })
  return file
}
function accepted(id: string, duplicate = false): FileImportDto {
  return { job_id: id, paper_id: id, batch_id: id, duplicate, paper_title: id, job_status: 'queued', polling_url: `/jobs/${id}` }
}
function deferred<T>() {
  let resolve: (value: T) => void = () => undefined
  const promise = new Promise<T>((done) => { resolve = done })
  return { promise, resolve }
}
beforeEach(() => upload.mockReset())

describe('PDF batch upload lifecycle', () => {
  it('keeps same-name files from different directories and skips only non-PDFs', () => {
    const { result } = renderHook(() => usePdfBatchUpload(pdfUploadLimits))
    const first = pdf('same.pdf', 'A/same.pdf')
    const second = pdf('same.pdf', 'B/same.pdf')
    act(() => result.current.addFiles([first, second, new File(['x'], 'note.txt')]))
    expect(result.current.items.map((item) => item.displayName)).toEqual(['A/same.pdf', 'B/same.pdf'])
    expect(new Set(result.current.items.map((item) => item.id)).size).toBe(2)
    expect(result.current.skippedCount).toBe(1)
  })

  it('serializes uploads, preserves partial success and retries failed files only with frozen metadata', async () => {
    const first = deferred<FileImportDto>()
    upload.mockImplementationOnce(() => first.promise)
      .mockRejectedValueOnce(new Error('network failed'))
      .mockResolvedValueOnce(accepted('duplicate', true))
    const onImported = vi.fn()
    const { result } = renderHook(() => usePdfBatchUpload(pdfUploadLimits))
    const files = [pdf('one.pdf'), pdf('two.pdf'), pdf('three.pdf')]
    act(() => result.current.addFiles(files))
    let submission: Promise<boolean> = Promise.resolve(false)
    act(() => { submission = result.current.submit({ ...metadata, paper_title: 'not shared' }, onImported) })
    expect(upload).toHaveBeenCalledTimes(1)
    expect(result.current.items[0].status).toBe('uploading')
    await act(async () => { first.resolve(accepted('one')); await submission })
    expect(upload).toHaveBeenCalledTimes(3)
    expect(result.current.items.map((item) => item.status)).toEqual(['success', 'failed', 'duplicate'])
    expect(result.current.summary).toMatchObject({ successCount: 1, duplicateCount: 1, failedCount: 1 })
    expect(onImported).toHaveBeenCalledTimes(1)
    expect(upload.mock.calls.every((call) => call[1]?.paper_title === undefined)).toBe(true)
    upload.mockResolvedValueOnce(accepted('two'))
    await act(async () => { await result.current.submit({ ...metadata, subject: 'physics', source_edition: 'student' }, onImported) })
    expect(upload).toHaveBeenCalledTimes(4)
    expect(upload.mock.calls[3][0]).toBe(files[1])
    expect(upload.mock.calls[3][1]).toMatchObject({ subject: 'math', source_edition: 'annotated' })
    expect(result.current.summary).toMatchObject({ successCount: 2, duplicateCount: 1, failedCount: 0 })
  })

  it('does not count byte transfer completion as server acceptance or allow double submission', async () => {
    const pending = deferred<FileImportDto>()
    upload.mockImplementation((_file, _metadata, options) => {
      options?.onUploadProgress?.({ loaded: 10, total: 10 })
      return pending.promise
    })
    const { result } = renderHook(() => usePdfBatchUpload(pdfUploadLimits))
    act(() => result.current.addFiles([pdf('one.pdf')]))
    let submission: Promise<boolean> = Promise.resolve(false)
    act(() => { submission = result.current.submit(metadata, vi.fn()) })
    expect(result.current.progress?.percent).toBe(100)
    expect(result.current.summary.successCount).toBe(0)
    await act(async () => { expect(await result.current.submit(metadata, vi.fn())).toBe(false) })
    expect(upload).toHaveBeenCalledTimes(1)
    await act(async () => { pending.resolve(accepted('one')); await submission })
    expect(result.current.summary.successCount).toBe(1)
  })

  it('ignores a previous file’s late progress while the next file uploads', async () => {
    const first = deferred<FileImportDto>()
    const second = deferred<FileImportDto>()
    upload.mockImplementationOnce(() => first.promise).mockImplementationOnce(() => second.promise)
    const { result } = renderHook(() => usePdfBatchUpload(pdfUploadLimits))
    act(() => result.current.addFiles([pdf('one.pdf'), pdf('two.pdf')]))
    let submission: Promise<boolean> = Promise.resolve(false)
    act(() => { submission = result.current.submit(metadata, vi.fn()) })
    const staleProgress = upload.mock.calls[0][2]?.onUploadProgress
    await act(async () => { first.resolve(accepted('one')) })
    await waitFor(() => expect(upload).toHaveBeenCalledTimes(2))
    act(() => staleProgress?.({ loaded: 10, total: 10 }))
    expect(result.current.progress).toMatchObject({ fileName: 'two.pdf', current: 2, percent: null })
    await act(async () => { second.resolve(accepted('two')); await submission })
  })

  it('cancels the current file and stops later files without losing accepted tasks', async () => {
    upload.mockResolvedValueOnce(accepted('one')).mockImplementationOnce((_file, _metadata, options) => new Promise((_resolve, reject) => {
      options?.signal?.addEventListener('abort', () => reject(new Error('aborted')), { once: true })
    }))
    const { result } = renderHook(() => usePdfBatchUpload(pdfUploadLimits))
    act(() => result.current.addFiles([pdf('one.pdf'), pdf('two.pdf'), pdf('three.pdf')]))
    let submission: Promise<boolean> = Promise.resolve(false)
    act(() => { submission = result.current.submit(metadata, vi.fn()) })
    await waitFor(() => expect(upload).toHaveBeenCalledTimes(2))
    await act(async () => { result.current.cancel(); await submission })
    expect(upload).toHaveBeenCalledTimes(2)
    expect(result.current.items.map((item) => item.status)).toEqual(['success', 'cancelled', 'cancelled'])
    expect(result.current.summary).toMatchObject({ successCount: 1, cancelledCount: 2 })
    upload.mockResolvedValueOnce(accepted('two')).mockResolvedValueOnce(accepted('three'))
    await act(async () => { await result.current.submit(metadata, vi.fn()) })
    expect(upload.mock.calls.map((call) => call[0].name)).toEqual(['one.pdf', 'two.pdf', 'two.pdf', 'three.pdf'])
    expect(result.current.summary).toMatchObject({ successCount: 3, cancelledCount: 0 })
  })

  it('keeps an acceptance received at cancellation time and never retries that file', async () => {
    const pending = deferred<FileImportDto>()
    upload.mockImplementationOnce(() => pending.promise)
    const onImported = vi.fn()
    const { result } = renderHook(() => usePdfBatchUpload(pdfUploadLimits))
    act(() => result.current.addFiles([pdf('one.pdf'), pdf('two.pdf')]))
    let submission: Promise<boolean> = Promise.resolve(false)
    act(() => { submission = result.current.submit(metadata, onImported) })
    act(() => result.current.cancel())
    await act(async () => { pending.resolve(accepted('one')); await submission })
    expect(result.current.items.map((item) => item.status)).toEqual(['success', 'cancelled'])
    upload.mockResolvedValueOnce(accepted('two'))
    await act(async () => { await result.current.submit(metadata, onImported) })
    expect(upload.mock.calls.map((call) => call[0].name)).toEqual(['one.pdf', 'two.pdf'])
  })

  it('refresh failure retains accepted results and a refresh retry never uploads again', async () => {
    upload.mockResolvedValueOnce(accepted('one'))
    const onImported = vi.fn().mockRejectedValueOnce(new Error('list unavailable')).mockResolvedValue(undefined)
    const { result } = renderHook(() => usePdfBatchUpload(pdfUploadLimits))
    act(() => result.current.addFiles([pdf('one.pdf')]))
    await act(async () => { await result.current.submit(metadata, onImported) })
    expect(result.current.summary.successCount).toBe(1)
    expect(result.current.refreshError).toContain('列表刷新失败')
    expect(result.current.canSubmit).toBe(false)
    await act(async () => { await result.current.refresh(onImported) })
    expect(upload).toHaveBeenCalledTimes(1)
    expect(onImported).toHaveBeenCalledTimes(2)
    expect(result.current.refreshError).toBeNull()
  })

  it('aborts on unmount and ignores late results instead of starting later files', async () => {
    const pending = deferred<FileImportDto>()
    upload.mockImplementationOnce(() => pending.promise)
    const onImported = vi.fn()
    const { result, unmount } = renderHook(() => usePdfBatchUpload(pdfUploadLimits))
    act(() => result.current.addFiles([pdf('one.pdf'), pdf('two.pdf')]))
    let submission: Promise<boolean> = Promise.resolve(false)
    act(() => { submission = result.current.submit(metadata, onImported) })
    const signal = upload.mock.calls[0][2]?.signal
    unmount()
    expect(signal?.aborted).toBe(true)
    await act(async () => { pending.resolve(accepted('late')); await submission })
    expect(upload).toHaveBeenCalledTimes(1)
    expect(onImported).not.toHaveBeenCalled()
  })

  it('rejects missing limits and invalid files locally while valid siblings still upload', async () => {
    const missing = renderHook(() => usePdfBatchUpload(null))
    act(() => missing.result.current.addFiles([pdf('one.pdf')]))
    await act(async () => { await missing.result.current.submit(metadata, vi.fn()) })
    expect(upload).not.toHaveBeenCalled()
    missing.unmount()
    upload.mockResolvedValue(accepted('valid'))
    const { result } = renderHook(() => usePdfBatchUpload({ ...pdfUploadLimits, max_file_bytes: 10 }))
    act(() => result.current.addFiles([
      new File([], 'empty.pdf', { type: 'application/pdf' }),
      new File(['x'.repeat(11)], 'large.pdf', { type: 'application/pdf' }), pdf('valid.pdf'),
    ]))
    await act(async () => { await result.current.submit(metadata, vi.fn()) })
    expect(upload).toHaveBeenCalledTimes(1)
    expect(result.current.items.map((item) => item.status)).toEqual(['failed', 'failed', 'success'])
  })
})
