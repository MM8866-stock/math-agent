import { render, screen, within } from '@testing-library/react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { QuestionContent, QuestionOptions } from '../../src/components/QuestionContent'
import { parseQuestionTables } from '../../src/lib/question-tables'

const particulate = ['颗粒物密度', '101.02', '87.02', '57.47', '21.85', '11.76', '8.86', '5.03', '4.63', '3.86']
const sulphur = ['二氧化硫密度', '119.47', '81.94', '53.20', '9.16', '6.60', '4.40', '3.31', '3.35', '3.86']
const table = `<table>${[particulate, sulphur].map(row => `<tr>${row.map(value => `<td>${value}</td>`).join('')}</tr>`).join('')}</table>`


describe('question data tables', () => {
  it('renders original question 17 as two rows of ten cells in a scrollable region', async () => {
    const { container } = render(<QuestionContent text={`数据如下：\n\n${table}\n\n(1)求概率。`} />)
    expect(container.firstElementChild).toHaveClass('min-w-0')
    const result = await screen.findByRole('table')
    const rows = within(result).getAllByRole('row')
    expect(rows).toHaveLength(2)
    expect(rows.map(row => within(row).getAllByRole('cell').map(cell => cell.textContent))).toEqual([particulate, sulphur])
    expect(screen.getByRole('region', { name: '题目数据表格' })).toHaveClass('overflow-x-auto')
    expect(screen.getByText(/数据如下/)).toBeVisible()
    expect(screen.getByText(/求概率/)).toBeVisible()
  })

  it('keeps formulas, entities, line breaks, empty cells and bounded spans', async () => {
    render(<QuestionContent text={'<table><tr><th colspan="2">A &amp; B</th></tr><tr><td rowspan="2">$x^2$<br>第二行</td><td></td></tr><tr><td colspan="999999">末项</td></tr></table>'} />)
    const result = await screen.findByRole('table')
    expect(within(result).getByRole('columnheader')).toHaveAttribute('colspan', '2')
    expect(result.querySelector('[rowspan="2"] .katex')).not.toBeNull()
    expect(result.textContent).toContain('A & B')
    expect(result.textContent).toContain('第二行')
    expect(result.querySelectorAll('td')[1].textContent).toBe('')
    expect(within(result).getByText('末项')).not.toHaveAttribute('colspan', '999999')
  })

  it('renders Markdown tables and cell math without changing plain options', async () => {
    render(<QuestionContent text={'说明\n\n| 项目 | 值 |\n| --- | --- |\n| $x$ | 1 |\n\n完毕'} />)
    const result = await screen.findByRole('table')
    expect(within(result).getAllByRole('row')).toHaveLength(2)
    expect(result.querySelector('.katex')).not.toBeNull()
    const options = render(<QuestionOptions value={['$1$', 'second']} />)
    expect(options.container.querySelector('table')).toBeNull()
    expect(options.container.querySelectorAll('li')).toHaveLength(2)
  })

  it('never mounts script, image, event, style or link HTML from a cell', async () => {
    const { container } = render(<QuestionContent text={'<table style="position:fixed" onclick="alert(1)"><tr><td onmouseover="alert(1)"><script>alert(1)</script><img src="https://evil.test/a" onerror="alert(1)"><svg onload="alert(1)"></svg><a href="javascript:alert(1)">安全文本</a></td></tr></table>'} />)
    const result = await screen.findByRole('table')
    expect(result.textContent).toContain('安全文本')
    expect(container.querySelector('script,img,svg,a,[onclick],[onmouseover],[onerror],[style]')).toBeNull()
  })

  it('does not show a stale table after switching questions', async () => {
    const view = render(<QuestionContent text={table} />)
    await screen.findByRole('table')
    view.rerender(<QuestionContent text="下一题 $x$" />)
    expect(screen.queryByRole('table')).toBeNull()
    expect(view.container.textContent).toContain('下一题')
  })

  it('preserves multiple tables but leaves fenced examples as text', () => {
    const result = parseQuestionTables(`${table}\n\n中间文字\n\n${table}`)
    expect(result?.filter(block => block.kind === 'table')).toHaveLength(2)
    expect(result?.some(block => block.kind === 'text' && block.text.includes('中间文字'))).toBe(true)
    expect(parseQuestionTables(`\`\`\`html\n${table}\n\`\`\``)).toBeNull()
  })

  it('falls back safely for invalid, nested or oversized tables', () => {
    expect(parseQuestionTables('<table><tr></tr></table>')).toBeNull()
    expect(parseQuestionTables('<table><tr><td><table><tr><td>nested</td></tr></table></td></tr></table>')).toBeNull()
    expect(parseQuestionTables(`${'x'.repeat(65_536)}${table}`)).toBeNull()
  })

  it('uses escaped text on the server without needing browser objects', () => {
    const markup = renderToStaticMarkup(<QuestionContent text={table} />)
    expect(markup).not.toContain('<table')
    expect(markup).toContain('&lt;table&gt;')
  })

  it('renders whitelisted inline tags inside both HTML and Markdown table cells while preserving literal tags', async () => {
    const htmlAdTable =
      '<table>' +
      '<tr><th colspan="2">Summer Camp &lt;i&gt;2025&lt;/i&gt;</th></tr>' +
      '<tr><td>Bring &lt;u&gt;mint&lt;/u&gt; ID<br>H&lt;sub&gt;2&lt;/sub&gt;O&lt;sup&gt;2&lt;/sup&gt;</td><td>&lt;u class="x"&gt;raw&lt;/u&gt; &lt;b&gt;lit&lt;/b&gt;</td></tr>' +
      '</table>'
    const view = render(<QuestionContent text={htmlAdTable} />)
    const htmlTableEl = await screen.findByRole('table')
    expect(htmlTableEl.querySelector('th')?.getAttribute('colspan')).toBe('2')
    expect(htmlTableEl.querySelector('th i')?.textContent).toBe('2025')
    expect(htmlTableEl.querySelector('td u')?.textContent).toBe('mint')
    expect(htmlTableEl.querySelector('td sub')?.textContent).toBe('2')
    expect(htmlTableEl.querySelector('td sup')?.textContent).toBe('2')
    expect(htmlTableEl.querySelector('td b')).toBeNull()
    expect(htmlTableEl.textContent).toContain('<u class="x">raw</u>')
    expect(htmlTableEl.textContent).toContain('<b>lit</b>')

    view.rerender(<QuestionContent text={'| Item | Value |\n| --- | --- |\n| <i>Note</i> | <u>key</u> |'} />)
    const mdTableEl = await screen.findByRole('table')
    expect(mdTableEl.querySelector('td i')?.textContent).toBe('Note')
    expect(mdTableEl.querySelector('td u')?.textContent).toBe('key')
  })

  it('wraps long or multi-line cells while keeping short data cells on one line', () => {
    const long = 'Realizing the importance of having fun with writing, and exploring essential elements'
    const { container } = render(<QuestionContent text={`<table><tr><td>x</td><td>${long}</td><td>A<br>B</td></tr></table>`} />)
    const [short, prose, lines] = Array.from(container.querySelectorAll('td'))
    expect(short.className).toContain('whitespace-nowrap')
    expect(prose.className).toContain('whitespace-pre-wrap')
    expect(prose.className).not.toContain('whitespace-nowrap')
    expect(lines.className).toContain('whitespace-pre-wrap')
  })
})
