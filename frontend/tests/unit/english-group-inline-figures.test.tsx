// 模块职责：前端自动化测试（frontend/tests/unit/english-group-inline-figures.test.tsx）。

import { screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { EnglishGroupView } from '@/components/EnglishGroupContent'
import { inlineFigurePaths, QuestionFigures, type QuestionFigure } from '@/components/QuestionContent'
import type { ValidatedEnglishGroup } from '@/lib/english-group'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'

const path = (id: string) => `/api/v1/question-candidates/c1/figures/${id}`
const figures: QuestionFigure[] = ['a1', 'a2', 'a3', 'a4', 'a5'].map((id) => ({
  artifactId: id, path: path(id), role: 'stem', optionLabel: null,
}))
const resolveUrl = (figure: QuestionFigure) => `/blob/${figure.artifactId}`

function group(options: string[]): ValidatedEnglishGroup {
  const passage = 'The term “seal” is often used to refer to both seals and sea lions.'
  return {
    kind: 'reading_comprehension',
    passageStart: 0,
    passageEnd: passage.length,
    group: {
      passage,
      items: [{
        number: '62',
        stem: 'Which of the following picture best illustrates a walrus?',
        options: options.map((text, index) => ({ label: 'ABCD'[index], text })),
      }],
    },
  }
}

describe('EnglishGroupView inline figures', () => {
  it('renders inline option figures in place and excludes them from the grid', () => {
    const resolved = group(['a2', 'a3', 'a4', 'a5'].map((id) => `![](${path(id)})`))
    const stem = `${resolved.group.passage}\n62. Which?\n${resolved.group.items[0].options.map((o) => `${o.label}. ${o.text}`).join('\n')}`
    const inline = inlineFigurePaths(stem)
    render(
      <EnglishGroupView
        resolved={resolved}
        inlineFigures={{ figures, resolveUrl }}
        passageFigures={<QuestionFigures value={figures.filter((f) => !inline.has(f.path)).map((f) => ({ artifact_id: f.artifactId, path: f.path, role: f.role }))} role="stem" label="题干配图" resolveUrl={resolveUrl} />}
      />,
    )
    const options = screen.getByRole('list', { name: '第 62 题选项' })
    for (const [label, id] of [['A', 'a2'], ['B', 'a3'], ['C', 'a4'], ['D', 'a5']]) {
      expect(within(options).getByAltText(`第 62 题选项 ${label} 配图`).getAttribute('src')).toBe(`/blob/${id}`)
    }
    const grid = screen.getByRole('region', { name: '题干配图' })
    expect(within(grid).getAllByRole('img').map((img) => img.getAttribute('src'))).toEqual(['/blob/a1'])
  })

  it('shows the unmatched notice for an inline path without a figure', () => {
    render(<EnglishGroupView resolved={group([`![](${path('zz')})`, 'seal', 'beaver', 'walrus'])} inlineFigures={{ figures, resolveUrl }} />)
    expect(screen.getByRole('alert').textContent).toContain('原文图片引用尚未匹配题干资产')
  })

  it('ignores non-controlled image targets', () => {
    render(<EnglishGroupView resolved={group(['![](https://x.test/y.png)', 'seal', 'beaver', 'walrus'])} inlineFigures={{ figures, resolveUrl }} />)
    expect(screen.queryByRole('img')).toBeNull()
    expect(screen.getByText('![](https://x.test/y.png)')).toBeTruthy()
    expect(inlineFigurePaths('![](https://x.test/y.png)').size).toBe(0)
  })
})
