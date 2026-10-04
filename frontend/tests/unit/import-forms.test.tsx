// 模块职责：导入表单交互（PDF拖拽与链接提纯）单元测试（frontend/tests/unit/import-forms.test.tsx）。

import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { PdfUploadForm } from '@/features/imports/PdfUploadForm'
import { ZjwUrlForm } from '@/features/imports/ZjwUrlForm'

describe('PdfUploadForm drag & drop', () => {
  it('handles drop event and propagates file', () => {
    const onFileChange = vi.fn()
    const onPaperTitleChange = vi.fn()

    render(
      <PdfUploadForm
        file={null}
        paperTitle=""
        subject="math"
        disabled={false}
        localError={null}
        onFileChange={onFileChange}
        onPaperTitleChange={onPaperTitleChange}
        onSubjectChange={vi.fn()}
      />
    )

    const label = screen.getByText('选择 PDF 文件').closest('label')
    expect(label).toBeInTheDocument()

    const dummyFile = new File(['dummy-content'], '2026年期末数学.pdf', { type: 'application/pdf' })

    fireEvent.dragOver(label!)
    expect(screen.getByText('松开鼠标即可上传 PDF 文件')).toBeInTheDocument()

    fireEvent.drop(label!, {
      dataTransfer: {
        files: [dummyFile],
      },
    })

    expect(onFileChange).toHaveBeenCalledWith(dummyFile)
    expect(onPaperTitleChange).toHaveBeenCalledWith('2026年期末数学')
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
