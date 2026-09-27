import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { QuestionContent, QuestionOptions } from '../../src/components/QuestionContent'

describe('QuestionContent', () => {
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
