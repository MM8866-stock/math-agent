import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import { AiReviewCorrectionDiff } from '@/features/reviews/AiReviewCorrectionDiff'

const sources = (node: Element) => [...node.querySelectorAll('.katex-mathml annotation')].map((item) => item.textContent)

// 不 mock QuestionContent/KaTeX：验证真实公式 DOM 与完整公式差异。
describe('修复前后渲染内容', () => {
  it('长文多处分散小改仅展示邻近内容，不整段红绿或展示全文', () => {
    const middle = '这段解释保持原样并且不需要审核员重复阅读。'.repeat(35)
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={'首段'.repeat(100) + '：第一个结论。' + middle + '原符号错误。' + '末段'.repeat(100)} after={'首段'.repeat(100) + '∴第一个结论。' + middle + '新符号正确。' + '末段'.repeat(100)} />)
    const preview = container.querySelector('[data-diff-side="before"]')!
    expect(preview.textContent!.length).toBeLessThan(250)
    expect([...preview.querySelectorAll('del')].map((x) => x.textContent).join('').length).toBeLessThan(20)
    expect(preview).not.toHaveTextContent(middle)
    expect(container.querySelector('details')).not.toHaveAttribute('open')
  })

  it('截图同类排版变化不占差异，后面的冒号改因此符号必须默认可见', () => {
    const same = '不变的解释文字。'.repeat(30)
    const before = String.raw`关于 $\pmb{x}$，区间 $\left[\frac{1}{2},3\right]$，函数 $f(x)=|x+\frac{1}{x} +a|$；` + same + String.raw`函数 $f(x)=|x+\frac{1}{x} +a|$，式 $\frac{10}{3} -t$，解得 $t=\frac{8}{3}$ ：此时函数。`
    const after = String.raw`关于 $x$，区间 $\left[\frac{1}{2}, 3\right]$，函数 $f(x)=|x+\frac{1}{x} + a|$；` + same + String.raw`函数 $f(x)=|x+\frac{1}{x} + a|$，式 $\frac{10}{3} - t$，解得 $t=\frac{8}{3}$．$\therefore$此时函数。`
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={before} after={after} />)
    const left = container.querySelector('[data-diff-side="before"]')!
    const right = container.querySelector('[data-diff-side="after"]')!
    expect([...left.querySelectorAll('del')].map((node) => node.textContent).join('')).toBe('：')
    expect(sources(right.querySelector('ins')!)).toContain(String.raw`\therefore`)
    expect(right.querySelector('ins')).toHaveTextContent('．')
    expect(left.querySelector('del .katex')).toBeNull()
    expect(container).not.toHaveTextContent('其余修改')
  })

  it('不再截掉第五处及更后的真正修改', () => {
    const before = Array.from({ length: 7 }, (_, i) => `第${i}段：${'保持内容'.repeat(25)}`).join('')
    const after = before.replaceAll('：', '∴')
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={before} after={after} />)
    expect(container.querySelectorAll('del')).toHaveLength(7)
    expect(container.querySelectorAll('ins')).toHaveLength(7)
  })

  it('仅排版差异不标色，原始两侧仍可完整查看', () => {
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={String.raw`式 $\pmb{x} + a$。`} after={'式$x+a$。'} />)
    expect(container.querySelector('del,ins')).toBeNull()
    expect(container).toHaveTextContent('仅有排版调整')
    expect(sources(container.querySelector('details')!)).toEqual([String.raw`\pmb{x} + a`, 'x+a'])
  })

  it.each([
    [String.raw`$\sin x$`, String.raw`$\sinx$`],
    [String.raw`$\text{a b}$`, String.raw`$\text{ab}$`],
    ['$x<1$', '$x>1$'],
    [String.raw`$\mathbf{x}$`, '$x$'],
    [String.raw`$\pmb{a+b}^2$`, '$a+b^2$'],
    [String.raw`$\sin\pmb{x}$`, String.raw`$\sinx$`],
    [String.raw`$\textbf{a b}$`, String.raw`$\textbf{ab}$`],
    [String.raw`$\textnormal{a b}$`, String.raw`$\textnormal{ab}$`],
    [String.raw`$\verb|a b|$`, String.raw`$\verb|ab|$`],
    [String.raw`$\verb|\pmb{x}|$`, String.raw`$\verb|{x}|$`],
    [String.raw`$\def\f{a}\f$`, String.raw`$\def\f a\f$`],
    ['$$x%omit\n+y$$', '$$x%omit+y$$'],
  ])('不把命令边界、文本空格或数学符号变化抹掉：%s', (before, after) => {
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={before} after={after} />)
    expect(container.querySelector('del')).not.toBeNull()
    expect(container.querySelector('ins')).not.toBeNull()
  })

  it('正文多空格仍保留英文单词边界', () => {
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before="not  equal" after="notequal" />)
    expect(container.querySelector('del')).not.toBeNull()
  })

  it('无法可靠对齐时提示核对全文，不伪造整段红绿', () => {
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={'甲'.repeat(1000)} after={'乙'.repeat(1000)} />)
    expect(container.querySelector('del,ins')).toBeNull()
    expect(container).toHaveTextContent('无法可靠逐处对齐')
    expect(container.querySelector('details')).not.toBeNull()
  })

  it('截图中的分数和区间渲染，符号差异保留且不拆公式', () => {
    const formula = String.raw`$y=x+\frac{1}{x}$`
    const interval = String.raw`$\left[\frac{1}{2},3\right]$`
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={`由题意，${formula}在区间${interval}上的图象。\n：此时函数`} after={`由题意，${formula}在区间${interval}上的图象。\n∴此时函数`} />)
    const before = container.querySelector('[data-diff-side="before"]')!
    const after = container.querySelector('[data-diff-side="after"]')!
    expect(sources(before)).toEqual([String.raw`y=x+\frac{1}{x}`, String.raw`\left[\frac{1}{2},3\right]`])
    expect(sources(after)).toEqual(sources(before))
    expect(before.querySelector('del')).toHaveTextContent('：')
    expect(after.querySelector('ins')).toHaveTextContent('∴')
    expect(container.querySelector('pre,code')).toBeNull()
  })

  it.each([
    [String.raw`$x_1$`, String.raw`$x$`, 'x_1', 'x'],
    [String.raw`$$\frac{1}{2}$$`, String.raw`$$\frac{2}{3}$$`, String.raw`\frac{1}{2}`, String.raw`\frac{2}{3}`],
    [String.raw`\(x<1\)`, String.raw`\(x\leq1\)`, 'x<1', String.raw`x\leq1`],
    [String.raw`\[x^2\]`, String.raw`\[x^3\]`, 'x^2', 'x^3'],
  ])('公式替换以完整数学单元高亮：%s', (before, after, left, right) => {
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={`公式${before}。`} after={`公式${after}。`} />)
    expect(sources(container.querySelector('del')!)).toEqual([left])
    expect(sources(container.querySelector('ins')!)).toEqual([right])
    expect(container.querySelector('code')).toBeNull()
  })

  it('长文摘要不从中间切断公式，完整展开同样渲染', async () => {
    const user = userEvent.setup()
    const formula = String.raw`$\frac{x+1}{x-1}$`
    const { container } = render(<AiReviewCorrectionDiff field="solution_text" before={'前'.repeat(300) + formula + '：结论'} after={'前'.repeat(300) + formula + '∴结论'} />)
    expect(sources(container.querySelector('[data-diff-side="before"]')!)).toEqual([String.raw`\frac{x+1}{x-1}`])
    await user.click(screen.getByText('展开完整修改前后内容'))
    const details = container.querySelector('details')!
    expect(within(details).getByText('修改前（完整）')).toBeVisible()
    expect(sources(details)).toEqual([String.raw`\frac{x+1}{x-1}`, String.raw`\frac{x+1}{x-1}`])
    expect(details.querySelector('pre,code')).toBeNull()
  })

  it('选项内公式及裸公式清单均渲染', () => {
    const { container, rerender } = render(<AiReviewCorrectionDiff field="options_json" before={[{ label: 'A', text: '$x_1$' }]} after={[{ label: 'A', text: '$x$' }]} />)
    expect(sources(container)).toEqual(['x_1', 'x'])
    rerender(<AiReviewCorrectionDiff field="formulas" before={[String.raw`\frac{1}{2}`]} after={{ items: [String.raw`\frac{2}{3}`] }} />)
    expect(sources(container)).toEqual([String.raw`\frac{1}{2}`, String.raw`\frac{2}{3}`])
    expect(container.querySelector('code')).toBeNull()
  })

  it('无效公式安全回退，恶意文本及 KaTeX 指令不产生图片或脚本', () => {
    const malicious = String.raw`<img src=x onerror="alert(1)"> $\htmlClass{evil}{x}$`
    const { container } = render(<AiReviewCorrectionDiff field="notes_text" before={String.raw`$\frac{$`} after={malicious} />)
    expect(container.querySelector('script,img,.evil')).toBeNull()
    expect(container).toHaveTextContent('<img src=x')
    expect(container.querySelector('code')).not.toBeNull()
  })
})
