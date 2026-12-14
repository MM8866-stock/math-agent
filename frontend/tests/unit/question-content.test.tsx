// 模块职责：前端自动化测试（frontend/tests/unit/question-content.test.tsx）。

import { renderStaticAsAdministrator as renderToStaticMarkup } from '../helpers/authenticated-component-fixture'
import { describe, expect, it } from 'vitest'

import { QuestionContent, QuestionFigures, QuestionOptions } from '../../src/components/QuestionContent'

describe('QuestionContent', () => {
  it('keeps paired punctuation with an inline formula without changing adjacent prose or block math', () => {
    const markup = renderToStaticMarkup(<QuestionContent text="条件（$n$），范围($x$)。结果（$$y$$）。" />)
    const container = document.createElement('div')
    container.innerHTML = markup
    const groups = container.querySelectorAll('.math-phrase')
    expect(groups).toHaveLength(2)
    expect(groups[0].firstChild?.textContent).toBe('（')
    expect(groups[0].lastChild?.textContent).toBe('），')
    expect(groups[1].lastChild?.textContent).toBe(')。')
    expect(container.querySelectorAll('.katex')).toHaveLength(3)
    expect(container.querySelector('.katex-display')?.closest('.math-phrase')).toBeNull()
  })

  it('shows imported fill-in-the-blank underscores without Markdown escape characters', () => {
    const markup = renderToStaticMarkup(
      <QuestionContent text={'已知 $\\frac{x}{2}=1$，则 x = \\_\\_\\_\\_。'} />,
    )

    expect(markup).toContain('x = ____。')
    expect(markup).not.toContain('\\_')
    expect(markup).toContain('class="katex"')
  })

  it('does not change escaped underscores inside a math expression', () => {
    const markup = renderToStaticMarkup(<QuestionContent text={'$a\\_b$'} />)

    expect(markup).toContain('a\\_b')
  })
})


describe('QuestionOptions', () => {
  it('renders wrapped option objects with their labels and math content', () => {
    const markup = renderToStaticMarkup(
      <QuestionOptions
        value={{
          options: [
            { label: 'A', text: '$0$' },
            { label: 'B', text: '$\\frac{35}{7}$' },
          ],
        }}
      />,
    )

    expect((markup.match(/<li /g) ?? [])).toHaveLength(2)
    expect(markup).toContain('<span class="font-medium">A</span>')
    expect(markup).toContain('<span class="font-medium">B</span>')
    expect((markup.match(/class="katex"/g) ?? [])).toHaveLength(2)
  })

  it('supports object arrays and fills missing labels by position', () => {
    const markup = renderToStaticMarkup(
      <QuestionOptions value={[{ label: 'X', text: 'one' }, { text: '$2$' }]} />,
    )

    expect(markup).toContain('<span class="font-medium">X</span>')
    expect(markup).toContain('<span class="font-medium">B</span>')
    expect(markup).toContain('one')
    expect(markup).toContain('class="katex"')
  })

  it('keeps legacy string arrays with positional labels', () => {
    const markup = renderToStaticMarkup(<QuestionOptions value={['$1$', 'second']} />)

    expect((markup.match(/<li /g) ?? [])).toHaveLength(2)
    expect(markup).toContain('<span class="font-medium">A</span>')
    expect(markup).toContain('<span class="font-medium">B</span>')
    expect(markup).toContain('second')
    expect(markup).toContain('class="katex"')
  })
})

describe('QuestionFigures', () => {
  it('separates stem, solution and unknown references without using old entries as stem', () => {
    const values = [
      { artifact_id: 'shared', path: '/stem', role: 'stem' },
      { artifact_id: 'shared', path: '/solution', role: 'solution' },
      { artifact_id: 'legacy', path: '/unknown' },
    ]
    const html = (role: 'stem' | 'solution' | 'unclassified') => renderToStaticMarkup(
      <QuestionFigures value={values} role={role} label={role} resolveUrl={(figure) => `/questions/q/figures/${figure.artifactId}`} />,
    )
    expect(html('stem')).toContain('title="/stem"')
    expect(html('stem')).not.toContain('/solution')
    expect(html('stem')).not.toContain('/unknown')
    expect(html('solution')).toContain('title="/solution"')
    expect(html('solution')).not.toContain('/stem')
    expect(html('unclassified')).toContain('title="/unknown"')
    expect(html('unclassified')).not.toContain('title="/stem"')
  })
})
