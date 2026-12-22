import { describe, expect, it } from 'vitest'

import { QuestionContent } from '../../src/components/QuestionContent'
import { renderStaticAsAdministrator as printMarkup } from '../helpers/authenticated-component-fixture'

describe('paper source arc compatibility', () => {
  it('renders the original point labels under real arcs only for opted-in paper stems', () => {
    const source = '弧 $\\wideparen{ME}$ 和 \\(\\wideparen{DN}\\)。\\[\\wideparen{ABC}\\]'
    const container = document.createElement('div')

    container.innerHTML = printMarkup(<QuestionContent text={source} />)
    expect(container.querySelectorAll('code')).toHaveLength(3)
    expect(container.querySelectorAll('math mover')).toHaveLength(0)

    container.innerHTML = printMarkup(<QuestionContent text={source} legacySourceArcs />)
    expect(container.querySelectorAll('code')).toHaveLength(0)
    const arcs = Array.from(container.querySelectorAll('math mover'))
    expect(arcs).toHaveLength(3)
    expect(arcs.map(arc => arc.firstElementChild?.textContent)).toEqual(['ME', 'DN', 'ABC'])
    expect(arcs.every(arc => arc.lastElementChild?.textContent === '⌢')).toBe(true)
  })

  it('does not rewrite prose, nested or out-of-scope arguments, or already supported formulas', () => {
    const source = '原文 \\wideparen{ME}；$\\wideparen{A_B}$、$\\wideparen{ABCD}$、$\\widehat{AB}$、$\\sqrt{x}$。'
    const plain = printMarkup(<QuestionContent text={source} />)
    expect(printMarkup(<QuestionContent text={source} legacySourceArcs />)).toBe(plain)
  })
})

