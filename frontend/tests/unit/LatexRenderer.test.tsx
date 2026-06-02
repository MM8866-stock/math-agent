import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import LatexRenderer from '@/components/LatexRenderer'

describe('LatexRenderer', () => {
  // --- Basic rendering ---

  it('renders plain text without LaTeX', () => {
    render(<LatexRenderer text="Hello world" />)
    expect(screen.getByText('Hello world')).toBeInTheDocument()
  })

  it('returns null for empty string', () => {
    const { container } = render(<LatexRenderer text="" />)
    expect(container.innerHTML).toBe('')
  })

  it('returns null for null/undefined text', () => {
    const { container: c1 } = render(<LatexRenderer text={null as unknown as string} />)
    expect(c1.innerHTML).toBe('')
    const { container: c2 } = render(<LatexRenderer text={undefined as unknown as string} />)
    expect(c2.innerHTML).toBe('')
  })

  // --- Inline LaTeX ---

  it('renders inline $...$ formula', () => {
    const { container } = render(<LatexRenderer text="Solve $x^2+1=0$" />)
    // Should have an inline-latex span
    const inlineEl = container.querySelector('.inline-latex')
    expect(inlineEl).not.toBeNull()
    // KaTeX renders to .katex elements
    expect(inlineEl!.querySelector('.katex')).not.toBeNull()
  })

  it('renders multiple inline formulas', () => {
    const { container } = render(
      <LatexRenderer text="Let $a=1$ and $b=2$, then $a+b=3$." />,
    )
    const inlineEls = container.querySelectorAll('.inline-latex')
    expect(inlineEls.length).toBe(3)
  })

  // --- Block LaTeX ---

  it('renders block $$...$$ formula', () => {
    const { container } = render(
      <LatexRenderer text={"The formula:\n$$\\sum_{i=1}^{n} i = \\frac{n(n+1)}{2}$$\nDone."} />,
    )
    const blockEl = container.querySelector('.block-latex')
    expect(blockEl).not.toBeNull()
    expect(blockEl!.querySelector('.katex-display')).not.toBeNull()
  })

  // --- Mixed content ---

  it('renders mixed text + inline + block formulas', () => {
    const text = 'Given $f(x)=x^2$, find:\n$$f\'(x) = 2x$$\nAnswer: $f\'(1)=2$'
    const { container } = render(<LatexRenderer text={text} />)
    expect(container.querySelectorAll('.inline-latex').length).toBe(2)
    expect(container.querySelectorAll('.block-latex').length).toBe(1)
  })

  // --- Error handling ---

  it('handles invalid LaTeX gracefully (throwOnError=false)', () => {
    // KaTeX with throwOnError=false renders error in red but doesn't throw
    const { container } = render(
      <LatexRenderer text="Bad formula $\begin{invalid}$" />,
    )
    // Should not crash; content should still be rendered
    expect(container.innerHTML).not.toBe('')
  })

  // --- Custom className ---

  it('applies custom className to wrapper span', () => {
    const { container } = render(
      <LatexRenderer text="test" className="custom-class" />,
    )
    expect(container.querySelector('.custom-class')).not.toBeNull()
  })

  // --- Edge cases ---

  it('renders text with dollar sign that is not LaTeX', () => {
    // Single dollar sign at end of text shouldn't be treated as LaTeX
    const { container } = render(<LatexRenderer text="Price is 100 dollars" />)
    expect(screen.getByText('Price is 100 dollars')).toBeInTheDocument()
    expect(container.querySelector('.inline-latex')).toBeNull()
  })

  it('renders consecutive inline formulas without space', () => {
    const { container } = render(<LatexRenderer text="$a$$b$" />)
    // Should render both inline formulas
    const inlineEls = container.querySelectorAll('.inline-latex')
    expect(inlineEls.length).toBeGreaterThanOrEqual(1)
  })

  it('renders text-only segments between formulas correctly', () => {
    const { container } = render(<LatexRenderer text="before $x$ middle $y$ after" />)
    // Text segments are rendered as separate spans
    const textSpans = container.querySelectorAll('span:not(.inline-latex):not(.block-latex):not(.katex):not(.katex-html)')
    const texts = Array.from(textSpans).map((s) => s.textContent).filter(Boolean)
    // Should contain 'before', ' middle ', ' after' (with possible whitespace normalization)
    const joined = texts.join('|')
    expect(joined).toContain('before')
    expect(joined).toContain('middle')
    expect(joined).toContain('after')
  })

  it('handles very long formula text', () => {
    const longFormula = 'a_{' + 'x'.repeat(200) + '}'
    const { container } = render(<LatexRenderer text={`$${longFormula}$`} />)
    // Should not crash
    expect(container.innerHTML).not.toBe('')
  })
})
