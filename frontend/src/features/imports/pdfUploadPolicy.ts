// 模块职责：前端业务功能模块（frontend/src/features/imports/pdfUploadPolicy.ts）。
/**
 * 模块职责：PDF 上传的前置校验规则，只依据后端给出的容量上限判断。
 */

import type { PdfUploadLimitsDto } from '@/lib/api'

/** 后端未提供可验证的容量时，入口不能自造一个更宽松的上限。 */
export function validPdfUploadLimits(value: PdfUploadLimitsDto | undefined): value is PdfUploadLimitsDto {
  return Boolean(value && [
    value.max_file_bytes, value.max_pages, value.max_render_pixels,
    value.crop_dpi, value.page_preview_dpi, value.max_asset_bytes, value.max_question_image_bytes,
    value.max_questions, value.max_layout_blocks, value.max_layout_input_chars,
  ].every((limit) => Number.isSafeInteger(limit) && limit > 0))
}

/** 校验待上传的 PDF：返回中文错误说明，通过校验时返回 null。 */
export function pdfFileIssue(file: Pick<File, 'name' | 'type' | 'size'> | null, limits: PdfUploadLimitsDto | null): string | null {
  if (!file) return null
  if (!file.name.toLowerCase().endsWith('.pdf') || (file.type !== '' && file.type !== 'application/pdf')) {
    return '当前仅支持 PDF 文件。'
  }
  if (file.size === 0) return 'PDF 文件为空，请重新选择。'
  if (limits && file.size > limits.max_file_bytes) {
    return `PDF 为 ${(file.size / 1024 / 1024).toFixed(1)} MiB，超过当前导入上限 ${limits.max_file_bytes / 1024 / 1024} MiB；请选择更小的文件。`
  }
  return null
}
