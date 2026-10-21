// 模块职责：导入表单交互（PDF拖拽与链接提纯）单元测试（frontend/tests/unit/import-forms.test.tsx）。

import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { PdfUploadForm } from '@/features/imports/PdfUploadForm'
import { ZjwUrlForm } from '@/features/imports/ZjwUrlForm'

describe('PdfUploadForm drag & drop', () => {
  it('propagates every dropped file and exposes multi-file and directory pickers', () => {
    const onFilesChange = vi.fn()
    render(
      <PdfUploadForm
        items={[]}
        skippedCount={0}
        paperTitle=""
        subject="math"
        disabled={false}
        started={false}
        limits={null}
        onFilesChange={onFilesChange}
        onRemoveFile={vi.fn()}
        onClear={vi.fn()}
        onPaperTitleChange={vi.fn()}
        onSubjectChange={vi.fn()}
      />,
    )
    const picker = screen.getByLabelText('选择 PDF 文件')
    const directory = screen.getByLabelText('选择文件夹')
    expect(picker).toHaveAttribute('multiple')
    expect(picker).toHaveAttribute('accept', '.pdf,application/pdf')
    expect(directory).toHaveAttribute('webkitdirectory')
    const dropTarget = screen.getByText(/支持多选或拖放多个 PDF/).parentElement
    if (!dropTarget) throw new Error('Missing PDF drop target')
    const files = ['one.pdf', 'two.pdf'].map((name) => new File(['%PDF-test'], name, { type: 'application/pdf' }))
    fireEvent.dragOver(dropTarget)
    fireEvent.drop(dropTarget, { dataTransfer: { files } })
    expect(onFilesChange).toHaveBeenCalledWith(files)
    fireEvent.change(directory, { target: { files } })
    expect(onFilesChange).toHaveBeenLastCalledWith(files)
  })
})

describe('ZjwUrlForm extract urls', () => {
  it('extracts urls from mixed text when clicked', () => {
    const onUrlsChange = vi.fn()
    render(
      <ZjwUrlForm
        urls={'请看这套卷：https://zujuan.xkw.com/gzsx/shijuan/123p1.html 和 https://zujuan.xkw.com/gzsx/shijuan/456p1.html 谢谢！'}
        subject="math"
        autoPaginate={true}
        classification={{
          items: [],
          acceptedUrls: [],
          detailCount: 0,
          listCount: 0,
          duplicateCount: 0,
          invalidCount: 0,
        }}
        disabled={false}
        onUrlsChange={onUrlsChange}
        onSubjectChange={vi.fn()}
        onAutoPaginateChange={vi.fn()}
      />
    )

    const extractBtn = screen.getByRole('button', { name: '提纯提取链接' })
    fireEvent.click(extractBtn)

    expect(onUrlsChange).toHaveBeenCalledWith(
      'https://zujuan.xkw.com/gzsx/shijuan/123p1.html\nhttps://zujuan.xkw.com/gzsx/shijuan/456p1.html'
    )
  })
})
