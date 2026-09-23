import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { QuestionContent } from '../../src/components/QuestionContent'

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
