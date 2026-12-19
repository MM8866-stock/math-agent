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

    const padX = 28
    const headerHeight = options.subtitle ? 64 : 44
    const footerHeight = options.footer ? 32 : 16
    const totalWidth = Math.ceil(baseWidth + padX * 2)
    const totalHeight = Math.ceil(headerHeight + baseHeight + footerHeight)
    const scale = 2

    const canvas = document.createElement('canvas')
    canvas.width = totalWidth * scale
    canvas.height = totalHeight * scale

    const ctx = canvas.getContext('2d')
    if (!ctx) {
      return { ok: false, message: '浏览器不支持画布导出。' }
    }

    ctx.scale(scale, scale)

    // 白底卡片背景
    ctx.fillStyle = '#FFFFFF'
    ctx.fillRect(0, 0, totalWidth, totalHeight)

    // 标题
    ctx.fillStyle = '#17253B'
    ctx.font = `600 16px ${EXPORT_FONT_FAMILY}`
    ctx.fillText(options.title, padX, 30)

    // 副标题
    if (options.subtitle) {
      ctx.fillStyle = '#64748B'
      ctx.font = `400 12px ${EXPORT_FONT_FAMILY}`
      ctx.fillText(options.subtitle, padX, 50)
    }

    // 绘制图表主体
    ctx.drawImage(image, padX, headerHeight, baseWidth, baseHeight)

    // 底部说明
    if (options.footer) {
      ctx.fillStyle = '#7B889B'
      ctx.font = `400 11px ${EXPORT_FONT_FAMILY}`
      ctx.fillText(options.footer, padX, headerHeight + baseHeight + 18)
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
