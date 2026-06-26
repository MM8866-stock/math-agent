import Image from 'next/image'

import LatexRenderer from '@/components/LatexRenderer'
import { Skeleton } from '@/components/Skeleton'
import type { DraftSource } from '@/lib/api'

import { backendAssetUrl, bboxLabel, blockDisplayText } from '../_utils/sourceTrace'

/**
 * 渲染草稿原文溯源侧栏。
 *
 * 参数:
 * source: 草稿来源文件、页图和 OCR 块数据。
 * loading: 是否正在加载溯源数据。
 * error: 加载失败消息。
 * activePage: 当前查看的页码。
 * onActivePageChange: 切换页码回调。
 * onClose: 关闭侧栏回调。
 *
 * 返回:
 * 支持页图预览、OCR 块列表和绑定标记的溯源面板。
 */
export function SourceTracePanel({
  source,
  loading,
  error,
  activePage,
  onActivePageChange,
  onClose,
}: {
  source: DraftSource | null
  loading: boolean
  error: string | null
  activePage: number | null
  onActivePageChange: (pageNo: number) => void
  onClose: () => void
}) {
  const currentPage = source?.pages.find((page) => page.page_no === activePage) || source?.pages[0]
  const pageImageUrl = backendAssetUrl(currentPage?.page_image_url)

  return (
    <aside
      data-testid="source-trace-panel"
      className="w-[520px] shrink-0 overflow-auto border-l border-slate-200 bg-white"
    >
      <div className="sticky top-0 z-10 border-b bg-white px-4 py-3">
        <div className="flex items-start justify-between gap-3">
          <div>
            <p className="text-sm font-semibold text-slate-800">源文档定位</p>
            <p className="mt-1 max-w-[420px] truncate text-xs text-slate-500" title={source?.filename || ''}>
              {source?.filename || '加载中'}
            </p>
          </div>
          <button
            onClick={onClose}
            className="rounded px-2 py-1 text-sm text-slate-500 hover:bg-slate-100"
          >
            关闭
          </button>
        </div>
      </div>

      <div className="space-y-4 p-4">
        {loading && (
          <div className="space-y-3">
            <Skeleton className="h-8 w-40" />
            <Skeleton className="h-48 w-full" />
            <Skeleton className="h-20 w-full" />
          </div>
        )}

        {!loading && error && (
          <div className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-700">
            {error}
          </div>
        )}

        {!loading && !error && source && source.pages.length === 0 && (
          <div className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
            暂无源定位数据
          </div>
        )}

        {!loading && !error && source && source.pages.length > 0 && (
          <>
            <div className="flex flex-wrap gap-2">
              {source.pages.map((page) => (
                <button
                  key={page.page_no}
                  onClick={() => onActivePageChange(page.page_no)}
                  className={`rounded px-3 py-1 text-sm ring-1 ${
                    currentPage?.page_no === page.page_no
                      ? 'bg-blue-600 text-white ring-blue-600'
                      : 'bg-white text-slate-700 ring-slate-200 hover:bg-slate-50'
                  }`}
                >
                  第 {page.page_no} 页
                </button>
              ))}
            </div>

            {currentPage && (
              <div className="space-y-4">
                {pageImageUrl && (
                  <div className="overflow-hidden rounded border bg-slate-50">
                    <Image
                      src={pageImageUrl}
                      alt={`源文档第 ${currentPage.page_no} 页`}
                      width={480}
                      height={680}
                      unoptimized
                      className="max-h-[360px] w-full object-contain"
                    />
                  </div>
                )}

                <div className="rounded border border-blue-100 bg-blue-50 p-3 text-xs text-blue-900">
                  <span>当前题绑定区块 {source.source_block_ids.length} 个</span>
                  {bboxLabel(currentPage.bbox) && (
                    <span className="ml-2">页内框: {bboxLabel(currentPage.bbox)}</span>
                  )}
                  {bboxLabel(source.source_bbox) && (
                    <span className="ml-2">合并框: {bboxLabel(source.source_bbox)}</span>
                  )}
                </div>

                <div className="space-y-2">
                  {currentPage.blocks.map((block) => {
                    const text = blockDisplayText(block)
                    const assetUrl = backendAssetUrl(block.asset_url)
                    return (
                      <div
                        key={block.block_id}
                        data-testid={block.linked ? 'source-linked-block' : 'source-block'}
                        className={`rounded border p-3 text-sm leading-7 ${
                          block.linked
                            ? 'border-blue-300 bg-blue-50 text-slate-900'
                            : 'border-slate-200 bg-white text-slate-700'
                        }`}
                      >
                        <div className="mb-1 flex flex-wrap items-center gap-2 text-xs text-slate-500">
                          <span>#{block.reading_order ?? '-'}</span>
                          <span>{block.block_type}</span>
                          {block.linked && <span className="rounded bg-blue-600 px-1.5 py-0.5 text-white">已绑定</span>}
                          {bboxLabel(block.bbox) && <span>{bboxLabel(block.bbox)}</span>}
                        </div>
                        {text ? (
                          <div className="whitespace-pre-wrap">
                            <LatexRenderer text={text} fileId={source.file_id} />
                          </div>
                        ) : assetUrl ? (
                          <Image
                            src={assetUrl}
                            alt="源文档图片区块"
                            width={320}
                            height={192}
                            unoptimized
                            className="max-h-48 object-contain"
                          />
                        ) : (
                          <span className="text-slate-400">空区块</span>
                        )}
                      </div>
                    )
                  })}
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  )
}

