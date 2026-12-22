import { describe, expect, it } from 'vitest'

import { QuestionContent } from '../../src/components/QuestionContent'
import { renderStaticAsAdministrator as printMarkup } from '../helpers/authenticated-component-fixture'

describe('legacy square-root fraction in paper stems', () => {
  it('groups only the known fraction in an opted-in math token', () => {
    const text = '旧式 $\\frac\\sqrt{2}{2}$ 和 \\[\\frac\\sqrt{2}{2}\\]'
    const box = document.createElement('div')
    box.innerHTML = printMarkup(<QuestionContent text={text} />)
    expect(box.querySelectorAll('code')).toHaveLength(2)
    box.innerHTML = printMarkup(<QuestionContent text={text} legacySourceSqrtFraction />)
    expect(box.querySelectorAll('code')).toHaveLength(0)
    expect(box.querySelectorAll('math mfrac msqrt')).toHaveLength(2)
    expect(Array.from(box.querySelectorAll('math annotation'), annotation => annotation.textContent)).toEqual([
      '\\frac{\\sqrt{2}}{2}', '\\frac{\\sqrt{2}}{2}',
    ])
  })

  it('does not touch prose, escaped commands, other operands, longer tokens or existing valid input', () => {
    const text = '原式 \\frac\\sqrt{2}{2}；$\\\\frac\\sqrt{2}{2}$、$\\frac\\sqrt{3}{2}$、$\\frac\\sqrt{2}{3}$、$\\frac\\sqrt{2}$、$x=\\frac\\sqrt{2}{2}$、$\\frac{\\sqrt{2}}{2}$。'
    expect(printMarkup(<QuestionContent text={text} legacySourceSqrtFraction />)).toBe(printMarkup(<QuestionContent text={text} />))
  })
})
