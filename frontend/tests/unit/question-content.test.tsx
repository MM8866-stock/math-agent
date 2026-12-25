// 模块职责：前端自动化测试（frontend/tests/unit/question-content.test.tsx）。

import { renderStaticAsAdministrator as renderToStaticMarkup } from '../helpers/authenticated-component-fixture'
import { cleanup, render } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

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

  it('adds a keyboard-accessible scroll region only to a measured wide formula', () => {
    let viewportWidth = 100
    const observe = vi.fn()
    const unobserve = vi.fn()
    let resize: ResizeObserverCallback | undefined
    vi.stubGlobal('ResizeObserver', class {
      observe = observe
      unobserve = unobserve

      constructor(callback: ResizeObserverCallback) {
        resize = callback
      }
    })
    const measure = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const formula = this.querySelector('[data-testid="react-katex"]')
      const tex = formula?.querySelector('annotation')?.textContent
      const width = formula?.parentElement === this ? (tex === 'x' ? 10 : 180) : viewportWidth
      return new DOMRect(0, 0, width, 24)
    })
    try {
      const { container } = render(<div className="question-math-layout"><QuestionContent text={'$x$ 和 $x+y+z$'} /></div>)
      const first = container.querySelectorAll('[data-testid="react-katex"]')[0].parentElement!.parentElement!
      const second = container.querySelectorAll('[data-testid="react-katex"]')[1].parentElement!.parentElement!
      expect(first).not.toHaveAttribute('data-math-scroll')
      expect(second).toHaveAttribute('data-math-scroll')
      expect(second).toHaveAccessibleName('长公式，可左右滚动')
      expect(second.tabIndex).toBe(0)
      viewportWidth = 200
      resize?.([{
        target: second,
        borderBoxSize: [],
        contentBoxSize: [],
        contentRect: new DOMRect(0, 0, 200, 24),
        devicePixelContentBoxSize: [],
      }], {} as ResizeObserver)
      expect(second).not.toHaveAttribute('data-math-scroll')
      expect(second).not.toHaveAttribute('tabindex')
      expect(second).not.toHaveAttribute('aria-label')
    } finally {
      cleanup()
      expect(unobserve).toHaveBeenCalledTimes(4)
      measure.mockRestore()
      vi.unstubAllGlobals()
    }
  })

  it('does not change escaped underscores inside a math expression', () => {
    const markup = renderToStaticMarkup(<QuestionContent text={'$a\\_b$'} />)

    expect(markup).toContain('a\\_b')
  })

  it('renders only attribute-less u, i, sup and sub tags while keeping other tags and math untouched', () => {
    const { container } = render(
      <QuestionContent
        text={'The <u>mint</u> coin in <i>The Fabelmans</i> uses H<sub>2</sub>O<sup>2</sup> and <u><i>nested</i></u>. Keep <u class="x">attr</u>, <b>bold</b>, <script>alert(1)</script>, unclosed <u>word and $x^2 + y_1$.'}
      />,
    )

    try {
      expect(Array.from(container.querySelectorAll('u')).map((el) => el.textContent)).toEqual(['mint', 'nested'])
      expect(Array.from(container.querySelectorAll('i')).map((el) => el.textContent)).toEqual(['The Fabelmans', 'nested'])
      expect(container.querySelector('sub')?.textContent).toBe('2')
      expect(container.querySelector('sup')?.textContent).toBe('2')
      expect(container.querySelector('b')).toBeNull()
      expect(container.querySelector('script')).toBeNull()
      expect(container.textContent).toContain('<u class="x">attr</u>')
      expect(container.textContent).toContain('<b>bold</b>')
      expect(container.textContent).toContain('<script>alert(1)</script>')
      expect(container.textContent).toContain('unclosed <u>word')
      expect(container.querySelector('.katex')).not.toBeNull()
    } finally {
      cleanup()
    }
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
