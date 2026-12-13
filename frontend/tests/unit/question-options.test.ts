// 模块职责：前端自动化测试（frontend/tests/unit/question-options.test.ts）。

import { describe, expect, it } from 'vitest'

import { isOptionLabel, optionBindingProblem, storedOptions } from '@/lib/question-options'

describe('选项身份解析', () => {
  it('结构化纯图选项保留标签与空文本，不因空文本整组丢弃', () => {
    expect(storedOptions({
      options: [
        { label: 'A', text: '' },
        { label: 'B', text: '' },
        { label: 'C', text: '' },
        { label: 'D', text: '' },
      ],
    })).toEqual([
      { label: 'A', text: '' },
      { label: 'B', text: '' },
      { label: 'C', text: '' },
      { label: 'D', text: '' },
    ])
  })

  it('保留非连续标签，不按数组位置重新生成', () => {
    expect(storedOptions({ options: [{ label: 'A', text: 'x' }, { label: 'C', text: 'y' }] }))
      .toEqual([{ label: 'A', text: 'x' }, { label: 'C', text: 'y' }])
  })

  it('旧字符串数组兼容：条目保留，空文本不再触发整组丢弃', () => {
    expect(storedOptions(['1', '2'])).toEqual([{ label: null, text: '1' }, { label: null, text: '2' }])
    expect(storedOptions(['1', '', '2'])).toEqual([
      { label: null, text: '1' },
      { label: null, text: '' },
      { label: null, text: '2' },
    ])
  })

  it('条目 text 不是字符串或容器非法时按不可核对返回空数组', () => {
    expect(storedOptions({ options: [{ label: 'A', text: 1 }] })).toEqual([])
    expect(storedOptions({ options: ['1', null] })).toEqual([])
    expect(storedOptions({ options: null })).toEqual([])
    expect(storedOptions('nonsense')).toEqual([])
    expect(storedOptions(null)).toEqual([])
  })

  it('isOptionLabel 只认 A–H 大写单字符', () => {
    for (const label of ['A', 'D', 'H']) expect(isOptionLabel(label)).toBe(true)
    for (const value of ['I', 'a', 'AB', '', null, 1]) expect(isOptionLabel(value)).toBe(false)
  })
})

describe('纯图选项关联门禁', () => {
  it('纯图选项缺关联配图时给出可执行阻塞原因', () => {
    const problem = optionBindingProblem(
      [{ label: 'A', text: '' }, { label: 'B', text: '文字' }],
      [],
    )
    expect(problem).toContain('选项 A')
    expect(problem).toContain('关联配图')
  })

  it('已排除的重复图不能充当纯图选项的有效绑定', () => {
    expect(optionBindingProblem([{ label: 'A', text: '' }], [
      { role: 'stem', option_label: 'A', duplicate_of: 'b' },
    ])).toContain('选项 A')
  })

  it('纯图选项已关联配图或选项有文字时不阻塞', () => {
    expect(optionBindingProblem(
      [{ label: 'A', text: '' }, { label: 'B', text: '文字' }],
      [{ option_label: 'A', role: 'stem' }],
    )).toBeNull()
    expect(optionBindingProblem([{ label: 'A', text: '文字' }], [])).toBeNull()
    expect(optionBindingProblem([], [])).toBeNull()
  })

  it('配图关联到不存在的选项标签时阻塞', () => {
    const problem = optionBindingProblem([{ label: 'A', text: '文字' }], [{ option_label: 'D', role: 'stem' }])
    expect(problem).toContain('选项 D')
    expect(problem).toContain('不存在')
  })
})

describe('审查补充身份边界', () => {
  it('空选项缺标签、重复标签、越界标签均阻塞批准，旧文字数组不受影响', () => {
    expect(optionBindingProblem([{ label: null, text: '' }, { label: 'B', text: '乙' }], [])).not.toBeNull()
    expect(optionBindingProblem([{ label: 'A', text: '甲' }, { label: 'A', text: '乙' }], [])).not.toBeNull()
    expect(optionBindingProblem([{ label: 'I', text: '甲' }], [])).not.toBeNull()
    expect(optionBindingProblem([{ label: null, text: '甲' }, { label: null, text: '乙' }], [])).toBeNull()
  })
})
