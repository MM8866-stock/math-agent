import { describe, expect, it } from 'vitest'
import { renderModelPreview } from '@/lib/model-preview'

function dom(content: string) {
  const result = renderModelPreview(content)
  const element = document.createElement('div')
  element.innerHTML = result.html
  return { result, element }
}

describe('bounded final model preview', () => {
  it('renders Markdown and ordinary fractions as MathML', () => {
    const { element, result } = dom('**题目**：$\\frac{x^2}{2}$')
    expect(result.fallback).toBe(false)
    expect(element.querySelector('strong')?.textContent).toBe('题目')
    expect(element.querySelector('math mfrac msup')).not.toBeNull()
  })

  it('never produces HTML, remote images, SVG or unsafe links from source', () => {
    const { element } = dom('<img src="https://evil.test/pixel" onerror="alert(1)"><script>alert(1)</script>\n\n![remote](https://evil.test/a.svg) [bad](javascript:alert%281%29) [safe](https://example.test/a)\n\n$\\href{javascript:alert(1)}{x}$')
    expect(element.querySelector('img,svg,script,iframe,style,[style],[onerror]')).toBeNull()
    expect([...element.querySelectorAll('a')].every((link) => link.href.startsWith('https://'))).toBe(true)
    expect(element.querySelector('a')?.rel).toContain('noopener')
    expect(element.querySelector('a')?.rel).toContain('noreferrer')
  })

  it('falls back to escaped text for deep nesting, excess nodes and oversized formulas', () => {
    for (const value of ['> '.repeat(40) + 'x', '$' + 'x'.repeat(2001) + '$']) {
      const result = renderModelPreview(value)
      expect(result.fallback).toBe(true)
      expect(result.html).not.toContain('<math')
    }
    expect(renderModelPreview('- x\n'.repeat(30), { maxNodes: 20 }).fallback).toBe(true)
  })

  it('does not retain macros between renders or expand recursive macros', () => {
    dom('$\\gdef\\custom{x}\\custom$')
    expect(dom('$\\custom$').element.querySelector('math')).toBeNull()
    expect(dom('$\\def\\loop{\\loop}\\loop$').element.querySelector('math')).toBeNull()
  })

  it('keeps code as text and handles display math without unsafe styling', () => {
    const { element } = dom('`$x$`\n\n$$\\begin{matrix}x&1\\\\2&y\\end{matrix}$$')
    expect(element.querySelector('code')?.textContent).toBe('$x$')
    expect(element.querySelectorAll('math')).toHaveLength(1)
    expect(element.querySelector('math mtable')).not.toBeNull()
    expect(element.querySelector('[style], svg')).toBeNull()
  })

  it('does not allow caller overrides to exceed hard formula or DOM limits', () => {
    expect(renderModelPreview('$' + 'x'.repeat(2001) + '$', { maxFormulaLength: 9000 }).fallback).toBe(true)
    expect(renderModelPreview('> '.repeat(40) + 'x', { maxDepth: 100 }).fallback).toBe(true)
    expect(renderModelPreview('- item\n'.repeat(2600), { maxNodes: 100000 }).fallback).toBe(true)
  })

  it.each(['javascript:alert(1)', 'data:text/html,hello', '//example.test/a', 'http://example.test/a', 'https://user:pass@example.test/a'])('removes non-public or non-HTTPS links: %s', (url) => {
    expect(dom(`[label](${url})`).element.querySelector('a')).toBeNull()
  })
})
