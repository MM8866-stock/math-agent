import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { AiReviewCorrectionDiff } from '@/features/reviews/AiReviewCorrectionDiff'

const highlighted = (container: HTMLElement, selector: 'del' | 'ins') =>
  [...container.querySelectorAll(selector)].map((node) => node.textContent).join('')

// 只比较展示层；使用真实 QuestionContent/KaTeX，不把数学解析 mock 成字符串。
describe('审核差异统一过滤可确认的格式噪声', () => {
  it.each([
    ['中 文 解 析。', '中文解析。'],
    ['由题意，\n  可得结论。', '由题意，可得结论。'],
    ['\n  中文\n解析。  ', '中文解析。'],
    ['由 $x$ 可得 $y$。', '由$x$可得$y$。'],
    ['令 $x$\n\t 为参数。', '令$x$为参数。'],
    [String.raw`$\arcsin x + \cos x$`, String.raw`$\arcsin  x+\cos  x$`],
    [String.raw`$\sqrt { x + 1 }$`, String.raw`$\sqrt{x+1}$`],
    [String.raw`$\frac { a + b } { c }$`, String.raw`$\frac{a+b}{c}$`],
    [String.raw`$x \, + \! y \quad + \qquad z$`, '$x+y+z$'],
    [String.raw`$\left( x + y \right)$`, '$(x+y)$'],
    [String.raw`$\left[ x, y \right]$`, '$[x,y]$'],
    [String.raw`$\dfrac{a}{b}$`, String.raw`$\frac{a}{b}$`],
    [String.raw`$\tfrac{a}{b}$`, String.raw`$\frac{a}{b}$`],
    ['$x + y$', String.raw`\(x+y\)`],
    ['$$x + y$$', String.raw`\[x+y\]`],
    ['$x+y$', '$$x+y$$'],
    ['$x +\n y$', '$x+y$'],
    [String.raw`$\pmb{x} + a$`, '$x+a$'],
    [String.raw`$\begin{matrix} a & b \\ c & d \end{matrix}$`, String.raw`$\begin{matrix}a&b\\c&d\end{matrix}$`],
  ])('纯格式变化不标色，仍有原始完整记录：%s', (before, after) => {
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={before} after={after} />)
    expect(container.querySelector('del,ins')).toBeNull()
    expect(container).toHaveTextContent('仅公式或排版格式调整')
    expect(container.querySelector('details')).not.toBeNull()
  })

  it.each([
    ['a part', 'apart'],
    ['not\nequal', 'notequal'],
    ['12 34', '1234'],
    ['café au', 'caféau'],
    ['α β', 'αβ'],
    ['$x-y$', '$x+y$'],
    ['$x_1$', '$x_2$'],
    ['$x^2$', '$x^3$'],
    ['$x=1$', '$x=2$'],
    ['$x<1$', '$x\\leq1$'],
    [String.raw`$\mathbf{x}$`, '$x$'],
    [String.raw`$\boldsymbol{x}$`, '$x$'],
    [String.raw`$\text{a b}$`, String.raw`$\text{ab}$`],
    [String.raw`$\text{a  b}$`, String.raw`$\text{a b}$`],
    [String.raw`$\operatorname{a b}$`, String.raw`$\operatorname{ab}$`],
    [String.raw`$\verb|a b|$`, String.raw`$\verb|ab|$`],
    [String.raw`$\sin x$`, String.raw`$\sinx$`],
    [String.raw`$\unknown x$`, String.raw`$\unknownx$`],
    [String.raw`$\def\f{a}\f$`, String.raw`$\def\f a\f$`],
    ['$$x%omit\n+y$$', '$$x%omit+y$$'],
    [String.raw`$\pmb{a+b}^2$`, '$a+b^2$'],
    [String.raw`$\left\{x\right\}$`, '$x$'],
    [String.raw`$\begin{matrix}a&b\end{matrix}$`, String.raw`$\begin{matrix}ab\end{matrix}$`],
    [String.raw`$x^\quad 2$`, '$x^2$'],
    [String.raw`$x_\quad y$`, '$x_y$'],
    [String.raw`$\frac \quad x y$`, String.raw`$\frac{x}{y}$`],
    [String.raw`$\sqrt \, x$`, String.raw`$\sqrt{x}$`],
    [String.raw`$x^\left(y\right)$`, String.raw`$x^(y)$`],
    [String.raw`$\sqrt\left(x+1\right)$`, String.raw`$\sqrt(x+1)$`],
    [String.raw`$\sqrt[3]\left(x+1\right)$`, String.raw`$\sqrt[3](x+1)$`],
    [String.raw`$\pmb{a b}$`, '$ab$'],
    [String.raw`$\color{red}{x}$`, String.raw`$\color{blue}{x}$`],
    [String.raw`$\text{中文 空格}$`, String.raw`$\text{中文空格}$`],
    [String.raw`$x\,y$`, '$x,y$'],
    [String.raw`$\mathchoice{1}{2}{3}{4}$`, String.raw`$$\mathchoice{1}{2}{3}{4}$$`],
    [String.raw`$\dfrac{\mathchoice{1}{2}{3}{4}}{x}$`, String.raw`$\frac{\mathchoice{1}{2}{3}{4}}{x}$`],
  ])('真实内容和无法确认的变化不被过滤：%s', (before, after) => {
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={before} after={after} />)
    expect(container.querySelector('del,ins')).not.toBeNull()
    expect(container).not.toHaveTextContent('仅公式或排版格式调整')
  })

  it('混合中文空格、换行与公式排版时，仅突出真实文字和数学内容', () => {
    const before = String.raw`由 题 意， $\dfrac { x } { 2 }$ 可 得` + '\n  结 论：错误。'
    const after = String.raw`由题意，$\frac{x}{2}$可得结论：正确。`
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={before} after={after} />)
    expect(highlighted(container, 'del')).toBe('错误')
    expect(highlighted(container, 'ins')).toBe('正确')
    expect(container.querySelector('del .katex,ins .katex')).toBeNull()
  })

  it('格式忽略不覆盖原始两侧全文和公式源码', () => {
    const before = String.raw`\(\dfrac { x } { 2 }\)`
    const after = '$$\\frac{x}{2}$$'
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={before} after={after} />)
    expect(container.querySelector('del,ins')).toBeNull()
    expect([...container.querySelectorAll('details .katex-mathml annotation')].map((node) => node.textContent))
      .toEqual([String.raw`\dfrac { x } { 2 }`, String.raw`\frac{x}{2}`])
  })

  it('中文全文保留换行和首尾空白，比较过程不改写调用者输入', () => {
    const before = '\n  中 文\n解 析。  '
    const after = '中文解析。'
    const record = { before, after }
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" {...record} />)
    const details = container.querySelector('details:last-of-type')!
    expect(details.querySelector('p + div')?.textContent).toBe(before)
    expect(record).toEqual({ before, after })
  })

  it.each(['stem_text', 'answer_text', 'solution_text', 'notes_text'])('文本字段共用同一格式比较：%s', (field) => {
    const { container } = render(<AiReviewCorrectionDiff field={field} before={String.raw`中 文 $\dfrac { x } { 2 }$`} after={String.raw`中文\[\frac{x}{2}\]`} />)
    expect(container.querySelector('del,ins')).toBeNull()
    expect(container).toHaveTextContent('仅公式或排版格式调整')
  })

  it.each([
    ['options_json', [{ label: 'A', text: String.raw`$\dfrac{x}{2}$` }], [{ label: 'A', text: String.raw`\(\frac{x}{2}\)` }]],
    ['formulas', [String.raw`\dfrac{x}{2}`], [String.raw`\frac{x}{2}`]],
  ] as const)('结构化字段共用同一公式比较：%s', (field, before, after) => {
    const { container } = render(<AiReviewCorrectionDiff field={field} before={before} after={after} />)
    expect(container.querySelector('del,ins')).toBeNull()
    expect(container).toHaveTextContent('仅公式或排版格式调整')
  })

  it.each([
    ['中文结论.', '中文结论．'],
    ['说明: 条件, 结论;', '说明： 条件， 结论；'],
    ['(结论)[注]!', '（结论）［注］！'],
  ])('正文 ASCII 标点的全半角字宽不标色且完整记录保真：%s', (before, after) => {
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={before} after={after} />)
    expect(container.querySelector('del,ins')).toBeNull()
    const original = container.querySelectorAll('details:last-of-type p + div')
    expect([...original].map((node) => node.textContent)).toEqual([before, after])
  })

  it.each([
    ['结论.', '结论。'],
    ['条件：结论', '条件，结论'],
    ['条件：结论', '条件∴结论'],
    ['结论', '结论．'],
    ['x²', 'x2'],
    ['①', '1'],
    [String.raw`$\text{a,b}$`, String.raw`$\text{a，b}$`],
  ])('不同标点、标点增删、数学原文和非字宽兼容字符仍标色：%s', (before, after) => {
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={before} after={after} />)
    expect(container.querySelector('del,ins')).not.toBeNull()
  })

  it('标点和数学改动只用底色标记，不用线条覆盖字形', () => {
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before="结论：错误." after={String.raw`结论$\therefore$正确．`} />)
    expect(highlighted(container, 'del')).toBe('：错误')
    expect(highlighted(container, 'ins')).not.toContain('．')
    expect(container.querySelector('ins .katex')).not.toBeNull()
    for (const node of container.querySelectorAll('del,ins')) expect(node).toHaveClass('no-underline')
  })

  it('配图归属变更也不画穿过字形的线条', () => {
    const { container } = render(<AiReviewCorrectionDiff field="figures" before={[{ figure_id: 'f1', role: 'stem' }]} after={[{ figure_id: 'f1', role: 'solution' }]} />)
    for (const node of container.querySelectorAll('del,ins')) expect(node).toHaveClass('no-underline')
    expect(container).toHaveTextContent('配图1：题干 → 解析')
  })

  it('插入和删除真实内容不要求两侧同时有标色', () => {
    const { container, rerender } = render(<AiReviewCorrectionDiff field="solution_text" before="中文结论。" after="中文新结论。" />)
    expect(highlighted(container, 'ins')).toBe('新')
    expect(container.querySelector('del')).toBeNull()
    rerender(<AiReviewCorrectionDiff field="solution_text" before="中文新结论。" after="中文结论。" />)
    expect(highlighted(container, 'del')).toBe('新')
    expect(container.querySelector('ins')).toBeNull()
  })
})

describe('题干中的普通文本与公式', () => {
  it('仅高亮实质变化，保留简单公式的完整渲染', () => {
    const { container } = render(<AiReviewCorrectionDiff field="stem_text" before="若 AD=2c，则 BC=2。" after="若 $AD=2c$，则 $BC=3$。" />)
    expect(highlighted(container, 'del')).toBe('BC=2')
    expect([...container.querySelectorAll('ins annotation')].map((x) => x.textContent)).toEqual(['BC=3'])
  })

  it.each(['5', '５'])('不能把小数 2.%s 的整数部分当题号去掉', (digit) => {
    const after = digit + '倍的长度为多少？'
    const { container } = render(<AiReviewCorrectionDiff field="stem_text" before={after + '\n2.' + after} after={after} />)
    expect(container).not.toHaveTextContent('删除重复题干')
    expect(container.querySelector('del')).not.toBeNull()
  })
})
