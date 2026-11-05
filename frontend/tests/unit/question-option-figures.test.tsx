// 模块职责：前端自动化测试（frontend/tests/unit/question-option-figures.test.tsx）。

import { renderStaticAsAdministrator as renderToStaticMarkup } from '../helpers/authenticated-component-fixture'
import { describe, expect, it } from 'vitest'

import { QuestionFigures, QuestionOptions } from '@/components/QuestionContent'

const OPTION_FIGURES = [
  { artifact_id: 'a1', path: '/questions/q1/figures/a1', role: 'stem', option_label: 'A' },
  { artifact_id: 'a2', path: '/questions/q1/figures/a2', role: 'stem' },
]

describe('选项配图展示', () => {
  it('纯图选项按标签展示受控配图，不要求文字', () => {
    const markup = renderToStaticMarkup(
      <QuestionOptions
        value={{ options: [{ label: 'A', text: '' }, { label: 'B', text: '文字选项' }] }}
        figures={OPTION_FIGURES}
        resolveUrl={(figure) => `blob:option-${figure.artifactId}`}
      />,
    )

    expect(markup).toContain('<span class="font-medium">A</span>')
    expect(markup).toContain('<span class="font-medium">B</span>')
    expect(markup).toContain('文字选项')
    // 选项 A 的图从受控路径解析，alt 与图注都标明选项身份。
    expect(markup).toContain('src="blob:option-a1"')
    expect(markup).toContain('alt="选项 A 配图"')
    expect(markup).toContain('选项 A 配图</figcaption>')
    // 选项 B 没有关联配图，不渲染图片。
    expect(markup).not.toContain('blob:option-a2')
    expect(markup).not.toContain('空选项')
    expect(markup).not.toContain('选项内容缺失')
  })

  it('一个选项可以关联多张配图', () => {
    const markup = renderToStaticMarkup(
      <QuestionOptions
        value={{ options: [{ label: 'A', text: '文字与图混合' }] }}
        figures={[
          { artifact_id: 'a1', path: '/f1', role: 'stem', option_label: 'A' },
          { artifact_id: 'a2', path: '/f2', role: 'stem', option_label: 'A' },
        ]}
        resolveUrl={(figure) => `blob:${figure.artifactId}`}
      />,
    )

    expect((markup.match(/<img /g) ?? [])).toHaveLength(2)
    expect(markup).toContain('src="blob:a1"')
    expect(markup).toContain('src="blob:a2"')
    expect(markup).toContain('文字与图混合')
  })

  it('没有 resolveUrl 时保留占位说明，不把占位当成功', () => {
    const markup = renderToStaticMarkup(
      <QuestionOptions
        value={{ options: [{ label: 'A', text: '' }] }}
        figures={[{ artifact_id: 'a1', path: '/f1', role: 'stem', option_label: 'A' }]}
      />,
    )

    expect(markup).toContain('请在来源 PDF 中查看题图')
    expect(markup).not.toContain('<img ')
  })

  it('非连续标签原样展示，不按位置补成 A/B', () => {
    const markup = renderToStaticMarkup(
      <QuestionOptions
        value={{ options: [{ label: 'A', text: '甲' }, { label: 'C', text: '乙' }] }}
        figures={[{ artifact_id: 'a1', path: '/f1', role: 'stem', option_label: 'C' }]}
        resolveUrl={(figure) => `blob:${figure.artifactId}`}
      />,
    )

    expect(markup).toContain('<span class="font-medium">A</span>')
    expect(markup).toContain('<span class="font-medium">C</span>')
    expect(markup).not.toContain('<span class="font-medium">B</span>')
    // 标签 C 的图按显式标签关联，不受数组位置影响。
    expect(markup).toContain('alt="选项 C 配图"')
  })

  it('选项关联图不进入题干网格，普通题干图仍按题图 N 连续编号', () => {
    const figures = [
      { artifact_id: 'a1', path: '/option', role: 'stem', option_label: 'A' },
      { artifact_id: 'a2', path: '/api/v1/question-candidates/q1/figures/a2', role: 'stem' },
      { artifact_id: 'a3', path: '/api/v1/question-candidates/q1/figures/a3', role: 'stem' },
    ]
    const stem = renderToStaticMarkup(
      <QuestionFigures value={figures} role="stem" label="题干配图" resolveUrl={(figure) => `blob:${figure.artifactId}`} />,
    )
    const all = renderToStaticMarkup(
      <QuestionFigures value={figures} resolveUrl={(figure) => `blob:${figure.artifactId}`} />,
    )

    // 选项图只在选项区展示，题干网格不重复列出。
    expect(stem).not.toContain('/option')
    expect(all).not.toContain('/option')
    // 普通题干图保持题图 N 编号，从 1 连续计数。
    expect(stem).toContain('题图 1</figcaption>')
    expect(stem).toContain('题图 2</figcaption>')
    expect((stem.match(/<img /g) ?? [])).toHaveLength(2)
    // 解析/未分类网格行为不变。
    const unclassified = renderToStaticMarkup(
      <QuestionFigures value={[{ artifact_id: 'a4', path: '/unknown' }]} role="unclassified" label="未分类配图" resolveUrl={() => 'blob:x'} />,
    )
    expect(unclassified).toContain('/unknown')
  })

  it('非法 option_label（超出 A–H）不进入选项关联，按普通题图处理', () => {
    const markup = renderToStaticMarkup(
      <QuestionOptions
        value={{ options: [{ label: 'A', text: '甲' }] }}
        figures={[{ artifact_id: 'a1', path: '/bad', role: 'stem', option_label: 'I' }]}
        resolveUrl={(figure) => `blob:${figure.artifactId}`}
      />,
    )
    expect(markup).not.toContain('<img ')
  })
})
