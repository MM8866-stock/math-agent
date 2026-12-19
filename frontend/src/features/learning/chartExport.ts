// 模块职责：将学情 SVG 图表以高分辨率白底 PNG 导出到本地下载。

import { sanitizeFilename } from './formatters'

export interface ExportSvgOptions {
  filename: string
  title: string
  subtitle?: string
  footer?: string
}

export type ExportSvgResult = { ok: true } | { ok: false; message: string }

const EXPORT_FONT_FAMILY =
  '"PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif'

const MIN_EXPORT_CONTENT_WIDTH = 420

/**
 * 按画布最大宽度对中英文混排文案进行换行，避免窄图导出时标题或脚注被截断。
 */
function wrapCanvasText(
  ctx: CanvasRenderingContext2D,
  text: string,
  maxWidth: number,
): string[] {
  const trimmed = text.trim()
  if (!trimmed) return []
  if (maxWidth <= 0 || ctx.measureText(trimmed).width <= maxWidth) {
    return [trimmed]
  }

  const tokens = trimmed.match(/[A-Za-z0-9._%+/-]+|\s+|[\s\S]/g) ?? [trimmed]
  const lines: string[] = []
  let current = ''

  const pushSplitToken = (token: string) => {
    for (const ch of token) {
      const candidate = current + ch
      if (current && ctx.measureText(candidate).width > maxWidth) {
        lines.push(current.trimEnd())
        current = ch.trimStart()
      } else {
        current = candidate
      }
    }
  }

  for (const token of tokens) {
    const candidate = current + token
    if (!current) {
      const cleanToken = token.trimStart()
      if (!cleanToken) continue
      if (ctx.measureText(cleanToken).width > maxWidth) {
        pushSplitToken(cleanToken)
      } else {
        current = cleanToken
      }
      continue
    }

    if (ctx.measureText(candidate).width <= maxWidth) {
      current = candidate
      continue
    }

    lines.push(current.trimEnd())
    const cleanToken = token.trimStart()
    if (!cleanToken) {
      current = ''
    } else if (ctx.measureText(cleanToken).width > maxWidth) {
      current = ''
      pushSplitToken(cleanToken)
    } else {
      current = cleanToken
    }
  }

  if (current.trim()) {
    lines.push(current.trimEnd())
  }

  return lines
}

/**
 * 将给定的 SVG 图表渲染到 2x 画布并触发浏览器 PNG 下载。
 * 失败时返回中文错误提示，不抛未捕获异常。
 */
export async function exportSvgToPng(
  svgElement: SVGSVGElement | null,
  options: ExportSvgOptions,
): Promise<ExportSvgResult> {
  if (!svgElement) {
    return { ok: false, message: '图表尚未就绪，暂无法导出。' }
  }

  let svgUrl: string | null = null
  let pngUrl: string | null = null

  try {
    const viewBox = svgElement.viewBox.baseVal
    const baseWidth = viewBox && viewBox.width > 0 ? viewBox.width : svgElement.clientWidth || 720
    const baseHeight = viewBox && viewBox.height > 0 ? viewBox.height : svgElement.clientHeight || 300

    const clone = svgElement.cloneNode(true)
    if (!(clone instanceof SVGSVGElement)) {
      return { ok: false, message: '无法读取图表矢量数据。' }
    }

    clone.removeAttribute('style')
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
    clone.setAttribute('width', String(baseWidth))
    clone.setAttribute('height', String(baseHeight))

    const serialized = new XMLSerializer().serializeToString(clone)
    const svgBlob = new Blob([serialized], { type: 'image/svg+xml;charset=utf-8' })
    svgUrl = URL.createObjectURL(svgBlob)

    const image = await new Promise<HTMLImageElement>((resolve, reject) => {
      const img = new Image()
      img.onload = () => resolve(img)
      img.onerror = () => reject(new Error('SVG 渲染失败'))
      img.src = svgUrl ?? ''
    })

    const canvas = document.createElement('canvas')
    const ctx = canvas.getContext('2d')
    if (!ctx) {
      return { ok: false, message: '浏览器不支持画布导出。' }
    }

    const padX = 28
    const contentWidth = Math.max(baseWidth, MIN_EXPORT_CONTENT_WIDTH)

    const titleFont = `600 16px ${EXPORT_FONT_FAMILY}`
    const subtitleFont = `400 12px ${EXPORT_FONT_FAMILY}`
    const footerFont = `400 11px ${EXPORT_FONT_FAMILY}`

    ctx.font = titleFont
    const titleLines = wrapCanvasText(ctx, options.title, contentWidth)

    ctx.font = subtitleFont
    const subtitleLines = options.subtitle
      ? wrapCanvasText(ctx, options.subtitle, contentWidth)
      : []

    ctx.font = footerFont
    const footerLines = options.footer
      ? wrapCanvasText(ctx, options.footer, contentWidth)
      : []

    const titleLineHeight = 22
    const subtitleLineHeight = 18
    const footerLineHeight = 16
    const topPad = 14
    const headerBottomGap = 12

    const headerHeight =
      topPad +
      Math.max(titleLines.length, 1) * titleLineHeight +
      (subtitleLines.length > 0 ? 4 + subtitleLines.length * subtitleLineHeight : 0) +
      headerBottomGap
    const footerHeight =
      footerLines.length > 0 ? 18 + (footerLines.length - 1) * footerLineHeight + 14 : 16

    const totalWidth = Math.ceil(contentWidth + padX * 2)
    const totalHeight = Math.ceil(headerHeight + baseHeight + footerHeight)
    const scale = 2

    canvas.width = totalWidth * scale
    canvas.height = totalHeight * scale

    ctx.scale(scale, scale)

    // 白底卡片背景
    ctx.fillStyle = '#FFFFFF'
    ctx.fillRect(0, 0, totalWidth, totalHeight)

    // 标题
    ctx.fillStyle = '#17253B'
    ctx.font = titleFont
    titleLines.forEach((line, index) => {
      ctx.fillText(line, padX, topPad + 16 + index * titleLineHeight)
    })

    // 副标题
    if (subtitleLines.length > 0) {
      const subtitleStartY = topPad + Math.max(titleLines.length, 1) * titleLineHeight + 4 + 12
      ctx.fillStyle = '#64748B'
      ctx.font = subtitleFont
      subtitleLines.forEach((line, index) => {
        ctx.fillText(line, padX, subtitleStartY + index * subtitleLineHeight)
      })
    }

    // 绘制图表主体（窄图在卡片内居中）
    const chartX = padX + (contentWidth - baseWidth) / 2
    ctx.drawImage(image, chartX, headerHeight, baseWidth, baseHeight)

    // 底部说明
    if (footerLines.length > 0) {
      ctx.fillStyle = '#7B889B'
      ctx.font = footerFont
      footerLines.forEach((line, index) => {
        ctx.fillText(line, padX, headerHeight + baseHeight + 18 + index * footerLineHeight)
      })
    }

    const pngBlob = await new Promise<Blob | null>((resolve) => {
      canvas.toBlob((blob) => resolve(blob), 'image/png')
    })

    if (!pngBlob) {
      return { ok: false, message: '生成 PNG 图片失败，请重试。' }
    }

    pngUrl = URL.createObjectURL(pngBlob)
    const anchor = document.createElement('a')
    anchor.href = pngUrl
    anchor.download = `${sanitizeFilename(options.filename)}.png`
    document.body.appendChild(anchor)
    anchor.click()
    document.body.removeChild(anchor)

    return { ok: true }
  } catch {
    return { ok: false, message: '导出 PNG 时发生错误，请稍后重试。' }
  } finally {
    if (svgUrl) URL.revokeObjectURL(svgUrl)
    if (pngUrl) {
      const urlToRevoke = pngUrl
      window.setTimeout(() => URL.revokeObjectURL(urlToRevoke), 1000)
    }
  }
}
