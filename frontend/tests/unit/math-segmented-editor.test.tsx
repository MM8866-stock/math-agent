import { fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { splitMathSegments } from '@/components/QuestionContent'
import { CandidateEditor, type CandidateDraft } from '@/features/reviews/CandidateEditor'
import { MATH_SEGMENT_HINT, MathSegmentedEditor } from '@/features/reviews/MathSegmentedEditor'
import type { ReviewContextDto } from '@/lib/api'

// 真实候选题干（新版整卷 MinerU 流程，题号 30）：题干、选项、答案、解析里都混着行内公式。
const STEM = String.raw`已知 $\vec{a}=(2,-1,3)$，$\vec{b}=(-1,4,-2)$，$\vec{c}=(7,5,\lambda)$，若 $\vec{a}$，$\vec{b}$，$\vec{c}$ 三向量不能构成空间的一个基底，则实数$\lambda$的值为（ ）．`
const STEM_TOKENS = [
  String.raw`$\vec{a}=(2,-1,3)$`,
  String.raw`$\vec{b}=(-1,4,-2)$`,
  String.raw`$\vec{c}=(7,5,\lambda)$`,
  String.raw`$\vec{a}$`,
  String.raw`$\vec{b}$`,
  String.raw`$\vec{c}$`,
  String.raw`$\lambda$`,
]
/** 把题干第一段文本 "已知 " 改成 "已知（改）" 后的完整字符串，公式段一个字都不许变。 */
const EDITED_STEM = String.raw`已知（改）$\vec{a}=(2,-1,3)$，$\vec{b}=(-1,4,-2)$，$\vec{c}=(7,5,\lambda)$，若 $\vec{a}$，$\vec{b}$，$\vec{c}$ 三向量不能构成空间的一个基底，则实数$\lambda$的值为（ ）．`
const OPTIONS = [
  String.raw`A．$\vec{a}=(2,-1,3)$`,
  String.raw`B．$\vec{b}=(-1,4,-2)$`,
  String.raw`C．$\vec{c}=(7,5,\lambda)$`,
  String.raw`D．$0$`,
]
const ANSWER = String.raw`$\lambda=-3$`
const SOLUTION = String.raw`因为 $\vec{a}$，$\vec{b}$，$\vec{c}$ 共面，所以 $\lambda=-3$。`
/** 题干 8 段文本 + 7 段公式；下面的输入框序号依赖这个切分。 */
const STEM_TEXT_SEGMENTS = 8

const draft: CandidateDraft = {
  questionType: 'choice',
  stem: STEM,
  options: OPTIONS,
  answer: ANSWER,
  solution: SOLUTION,
}

function context(): ReviewContextDto {
  return {
    candidate: {
      id: 'candidate-1',
      status: 'review_required',
      question_type: 'choice',
      stem_text: STEM,
      options_json: OPTIONS,
      answer_text: ANSWER,
      solution_text: SOLUTION,
      formulas: null,
      figures: [],
      content_fingerprint: 'd'.repeat(64),
      embedding_status: 'ready',
      version: 1,
      hard_gate_failed: true,
      duplicate_of_question_id: null,
      question_no: '30',
      page_range: { start: 1, end: 1 },
      markdown_span: { start: 0, end: 20 },
      block_ids: ['block-1'],
      split_evidence: { problems: [] },
      duplicate_evidence: null,
      bundle_hash: 'a'.repeat(64),
      content_hash: 'b'.repeat(64),
    },
    paper: { id: 'paper-1', paper_title: '空间向量及其运算（易）(学生版)', standard_file_id: null, source_url: null },
    formal_question: null,
    source: { page_range: { start: 1, end: 1 }, markdown_span: { start: 0, end: 20 }, block_ids: ['block-1'] },
    relation_id: null,
  }
}

function Editor({ initial = draft, onChange }: { initial?: CandidateDraft; onChange?: (next: CandidateDraft) => void }) {
  const [state, setState] = useState(initial)
  return (
    <CandidateEditor
      context={context()}
      draft={state}
      repaired={false}
      busy={false}
      submissionDisabled={false}
      error={null}
      onDraftChange={(next) => {
        onChange?.(next)
        setState(next)
      }}
      onSave={() => {}}
      onApprove={() => {}}
      onDuplicate={() => {}}
      onReject={() => {}}
      onNext={() => {}}
    />
  )
}

function SegmentedHarness({ initial, onChange }: { initial: string; onChange: (next: string) => void }) {
  const [value, setValue] = useState(initial)
  return (
    <MathSegmentedEditor
      value={value}
      onChange={(next) => {
        onChange(next)
        setValue(next)
      }}
    />
  )
}

/** 模拟「切换候选题」：value 由外部整块换掉，而不是编辑器自己编辑产生的。 */
function SwitchedHarness({ initial, next }: { initial: string; next: string }) {
  const [value, setValue] = useState(initial)
  return (
    <>
      <button type="button" onClick={() => setValue(next)}>换另一道题</button>
      <MathSegmentedEditor value={value} onChange={setValue} />
    </>
  )
}

/**
 * 编辑区的分段顺序：文本段是直接挂在编辑区根节点下的 textarea，公式段是 KaTeX 容器。
 * 用来核对文本槽位有没有被吃掉、输入框是否还在原位。
 */
function segmentLayout(): string[] {
  const grid = screen.getAllByRole('textbox')[0]?.parentElement
  return Array.from(grid?.children ?? []).map((child) => (
    child.tagName === 'TEXTAREA' ? `text:${(child as HTMLTextAreaElement).value}` : 'math'
  ))
}

function inputValues(region: HTMLElement): string[] {
  return [...region.querySelectorAll('textarea, input')].map((field) => (field as HTMLTextAreaElement).value)
}

describe('公式分词 splitMathSegments', () => {
  it('真实题干切成 8 段文本和 7 段公式，拼回与原文逐字节一致', () => {
    const segments = splitMathSegments(STEM)

    expect(segments.filter((segment) => segment.kind === 'math').map((segment) => segment.text)).toEqual(STEM_TOKENS)
    expect(segments.map((segment) => segment.kind)).toEqual([
      'text', 'math', 'text', 'math', 'text', 'math', 'text', 'math',
      'text', 'math', 'text', 'math', 'text', 'math', 'text',
    ])
    expect(segments.filter((segment) => segment.kind === 'text')).toHaveLength(STEM_TEXT_SEGMENTS)
    // 拼回必须是同一份源字符串：分隔符、反斜杠、空格都不许多一个少一个。
    expect(segments.map((segment) => segment.text).join('')).toBe(STEM)
  })

  it('纯文本、中英混排和无公式的文本都只是一个文本段', () => {
    expect(splitMathSegments('已知集合 A…')).toEqual([{ kind: 'text', text: '已知集合 A…' }])
    expect(splitMathSegments('已知函数 f(x)=x+1 在 [0,1] 上单调递增 by definition')).toEqual([
      { kind: 'text', text: '已知函数 f(x)=x+1 在 [0,1] 上单调递增 by definition' },
    ])
    expect(splitMathSegments('')).toEqual([])
  })

  it('$$ 块公式与 \\[、\\( 分隔符都识别为公式，并原样保留分隔符', () => {
    const text = String.raw`先算 $$\frac{35}{7}=5$$ 再看 \(\lambda\) 和 \[\vec{a}\]．`
    const segments = splitMathSegments(text)

    expect(segments.filter((segment) => segment.kind === 'math').map((segment) => segment.text)).toEqual([
      String.raw`$$\frac{35}{7}=5$$`,
      String.raw`\(\lambda\)`,
      String.raw`\[\vec{a}\]`,
    ])
    expect(segments.map((segment) => segment.text).join('')).toBe(text)
  })
})

describe('分段编辑 MathSegmentedEditor', () => {
  it('公式段渲染成 KaTeX 而不是输入框，文本段是可编辑输入框', () => {
    render(<SegmentedHarness initial={STEM} onChange={() => {}} />)

    const fields = screen.getAllByRole('textbox')
    expect(fields).toHaveLength(STEM_TEXT_SEGMENTS)
    expect(fields.every((field) => !(field as HTMLTextAreaElement).value.includes('$'))).toBe(true)
    expect(document.querySelectorAll('input')).toHaveLength(0)

    const formulas = screen.getAllByLabelText(MATH_SEGMENT_HINT)
    expect(formulas).toHaveLength(STEM_TOKENS.length)
    expect(formulas[0]).toHaveAttribute('title', MATH_SEGMENT_HINT)
    expect(document.querySelectorAll('.katex')).toHaveLength(STEM_TOKENS.length)
  })

  it('改文本段后按原顺序拼回，公式 token 逐字节不变', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(<SegmentedHarness initial={STEM} onChange={onChange} />)

    const fields = screen.getAllByRole('textbox')
    expect(fields[0]).toHaveValue('已知 ')
    // 在段尾接着打字，和原来在 textarea 里编辑一样。
    await user.type(fields[0], '补充')
    expect(onChange).toHaveBeenLastCalledWith(STEM.replace('已知 ', '已知 补充'))

    // 全选替换（浏览器里就是一次 input 事件），改掉第一段文本。
    fireEvent.change(fields[0], { target: { value: '已知（改）' } })

    const next = onChange.mock.calls.at(-1)?.[0] as string
    expect(next).toBe(EDITED_STEM)
    expect(EDITED_STEM).toBe(STEM.replace('已知 ', '已知（改）'))
    // 把改掉的那段文本换回原文，其余必须与原文完全相同：公式的 $、\、括号一个字节都没动。
    expect(next.replace('已知（改）', '已知 ')).toBe(STEM)
    expect(splitMathSegments(next).filter((segment) => segment.kind === 'math').map((segment) => segment.text)).toEqual(STEM_TOKENS)
  })

  it('清空中间文本段后输入框留在原位，新文字拼回原来那一段', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(<SegmentedHarness initial={STEM} onChange={onChange} />)

    // 分段里 index 2 是两个公式之间的“，”；文本框只对应文本段，所以它是第 2 个输入框（下标 1）。
    expect(segmentLayout()[2]).toBe('text:，')
    await user.clear(screen.getAllByRole('textbox')[1])

    expect(onChange).toHaveBeenLastCalledWith(STEM.replace('，', ''))
    // 空槽位继续存在：输入框个数、顺序和公式段都不变，输入框没有被挪到公式后面。
    expect(segmentLayout()).toEqual([
      'text:已知 ', 'math', 'text:', 'math', 'text:，', 'math', 'text:，若 ', 'math',
      'text:，', 'math', 'text:，', 'math', 'text: 三向量不能构成空间的一个基底，则实数', 'math', 'text:的值为（ ）．',
    ])

    // 在这个空槽位里接着输入：文字落在两个公式之间，既不会拼到末尾，也不是接在别的公式后面。
    await user.type(screen.getAllByRole('textbox')[1], '故')
    const next = onChange.mock.calls.at(-1)?.[0] as string
    expect(next).toBe(STEM.replace('，', '故'))
    expect(next.indexOf('故')).toBe(STEM.indexOf('，'))
  })

  it('清空开头文本段后输入框不会跑到公式后面', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(<SegmentedHarness initial={STEM} onChange={onChange} />)

    await user.clear(screen.getAllByRole('textbox')[0])

    // 第 1 段变空后仍然留在第一位，公式跟在它后面。
    expect(screen.getAllByRole('textbox')).toHaveLength(STEM_TEXT_SEGMENTS)
    expect(screen.getAllByRole('textbox')[0]).toHaveValue('')
    expect(segmentLayout()[0]).toBe('text:')
    expect(segmentLayout()[1]).toBe('math')

    await user.type(screen.getAllByRole('textbox')[0], '设')
    expect(onChange).toHaveBeenLastCalledWith(`设${STEM.slice('已知 '.length)}`)
  })

  it('外部换 value（换成另一道题）时按新值重新分词', async () => {
    // 另一道题：分段结构与 STEM 不同，用来验证只有外部改动才重新分词。
    const otherStem = '设函数 $f(x)=x^2$，则 $f(1)$ 的值是（ ）．'
    const user = userEvent.setup()
    render(<SwitchedHarness initial={STEM} next={otherStem} />)

    await user.clear(screen.getAllByRole('textbox')[2])
    expect(screen.getAllByRole('textbox')).toHaveLength(STEM_TEXT_SEGMENTS)

    await user.click(screen.getByRole('button', { name: '换另一道题' }))

    // 外部改动会重置分段：旧值的空槽位不再保留，段数和内容都按新值来。
    expect(segmentLayout()).toEqual(['text:设函数 ', 'math', 'text:，则 ', 'math', 'text: 的值是（ ）．'])
    expect(screen.getAllByLabelText(MATH_SEGMENT_HINT)).toHaveLength(2)
    expect(screen.queryByDisplayValue('已知 ')).not.toBeInTheDocument()
  })

  it('纯公式字段也留一个可输入的文本段，选项 $0$ 不能没有输入框', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(<SegmentedHarness initial="$0$" onChange={onChange} />)

    expect(screen.getAllByLabelText(MATH_SEGMENT_HINT)).toHaveLength(1)
    const field = screen.getByRole('textbox')
    expect(field).toHaveValue('')
    await user.type(field, '（补）')
    expect(onChange).toHaveBeenLastCalledWith('$0$（补）')
  })

  it('空值仍给一个可输入的文本段，不崩', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(<SegmentedHarness initial="" onChange={onChange} />)

    const field = screen.getByRole('textbox')
    expect(field).toHaveValue('')
    await user.type(field, '空选项内容')
    expect(onChange).toHaveBeenLastCalledWith('空选项内容')
    expect(screen.queryAllByLabelText(MATH_SEGMENT_HINT)).toHaveLength(0)
  })

  it('disabled 时文本段只读，公式段照常渲染', () => {
    render(<MathSegmentedEditor value={String.raw`A．$\vec{a}$`} disabled onChange={() => {}} />)

    expect(screen.getByRole('textbox')).toBeDisabled()
    expect(screen.getAllByLabelText('公式（暂不支持直接编辑）')).toHaveLength(1)
    expect(document.querySelectorAll('.katex')).toHaveLength(1)
    expect(document.querySelectorAll('input')).toHaveLength(0)
  })
})

describe('第二次审核编辑区走分段编辑', () => {
  it('题干与选项的输入框里没有 $ 源码，公式渲染成 KaTeX', async () => {
    render(<Editor />)
    const editor = await screen.findByRole('region', { name: '候选题编辑' })

    expect(inputValues(editor).filter((value) => value.includes('$'))).toEqual([])
    expect(editor.querySelectorAll('.katex').length).toBeGreaterThan(0)
  })

  it('展开答案与解析后同样不暴露源码，公式仍然渲染', async () => {
    const user = userEvent.setup()
    render(<Editor />)
    const editor = await screen.findByRole('region', { name: '候选题编辑' })
    await user.click(within(editor).getByRole('button', { name: '展开答案与解析' }))

    expect(inputValues(editor).filter((value) => value.includes('$'))).toEqual([])
    expect(within(editor).getAllByLabelText('公式（暂不支持直接编辑）').length).toBeGreaterThan(0)
  })

  it('改题干文本段只改那段文本，公式逐字节保留', async () => {
    const user = userEvent.setup()
    const drafts: CandidateDraft[] = []
    render(<Editor onChange={(next) => drafts.push(next)} />)
    const editor = await screen.findByRole('region', { name: '候选题编辑' })

    const stem = within(editor).getAllByRole('textbox')[0]
    expect(stem).toHaveValue('已知 ')
    await user.type(stem, '（已知）')

    const next = drafts.at(-1)
    expect(next?.stem).toBe(STEM.replace('已知 ', '已知 （已知）'))
    expect(next?.stem.replace('已知 （已知）', '已知 ')).toBe(STEM)
    expect(next?.options).toEqual(OPTIONS)
  })

  it('改选项文本段只改那段文本，其他选项一个字不变', async () => {
    const user = userEvent.setup()
    const drafts: CandidateDraft[] = []
    render(<Editor onChange={(next) => drafts.push(next)} />)
    const editor = await screen.findByRole('region', { name: '候选题编辑' })

    const fields = within(editor).getAllByRole('textbox')
    expect(fields).toHaveLength(STEM_TEXT_SEGMENTS + OPTIONS.length)
    const optionA = fields[STEM_TEXT_SEGMENTS]
    expect(optionA).toHaveValue('A．')
    await user.type(optionA, '（改）')

    const next = drafts.at(-1)
    expect(next?.options[0]).toBe(String.raw`A．（改）$\vec{a}=(2,-1,3)$`)
    expect(next?.options.slice(1)).toEqual(OPTIONS.slice(1))
    expect(next?.stem).toBe(STEM)
  })

  it('添加选项后新字段仍然可以输入', async () => {
    const user = userEvent.setup()
    const drafts: CandidateDraft[] = []
    render(<Editor onChange={(next) => drafts.push(next)} />)
    const editor = await screen.findByRole('region', { name: '候选题编辑' })

    await user.click(within(editor).getByRole('button', { name: '添加选项' }))
    expect(drafts.at(-1)?.options).toEqual([...OPTIONS, ''])

    const fields = within(editor).getAllByRole('textbox')
    const added = fields[fields.length - 1]
    expect(added).toHaveValue('')
    await user.type(added, String.raw`E．$2$`)
    expect(drafts.at(-1)?.options.at(-1)).toBe(String.raw`E．$2$`)
  })

  it('点纯公式选项的公式或题号不会触发删除', async () => {
    const user = userEvent.setup()
    const drafts: CandidateDraft[] = []
    render(<Editor initial={{ ...draft, stem: '已知集合 A…', options: ['$0$', '$2$'] }} onChange={(next) => drafts.push(next)} />)
    const editor = await screen.findByRole('region', { name: '候选题编辑' })

    const formulas = within(editor).getAllByLabelText(MATH_SEGMENT_HINT)
    expect(formulas).toHaveLength(2)
    await user.click(formulas[0])
    await user.click(within(editor).getAllByText('A')[0])

    // 纯公式选项没有输入框，label 里只剩下“删除”按钮；点公式不能被浏览器转发成删除。
    expect(drafts).toEqual([])
    expect(within(editor).getAllByRole('button', { name: '删除' })).toHaveLength(2)
  })
})
