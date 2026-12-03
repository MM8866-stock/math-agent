// 模块职责：盲审单题组件的可见行为（图归属、折叠、白名单），不依赖网络与来源题。

import type { ReactElement } from 'react'
import { fireEvent, screen } from '@testing-library/react'
import { expect, it } from 'vitest'

import { BlindQuestion } from '@/features/difficulty-reference/BlindQuestion'
import type { BlindEntryView } from '@/features/difficulty-reference/types'
import { renderWithAuth, testRegularUser } from '../helpers/authenticated-component-fixture'

const render = (ui: ReactElement) => renderWithAuth(ui, testRegularUser)

const SET_ID = '00000000-0000-0000-0000-0000000000c1'
const ENTRY_ID = '00000000-0000-0000-0000-0000000000e1'
const STEM_FIGURE = '00000000-0000-0000-0000-0000000000f1'
const OPTION_FIGURE = '00000000-0000-0000-0000-0000000000f2'
const UNKNOWN_FIGURE = '00000000-0000-0000-0000-0000000000f3'
const SOLUTION_FIGURE = '00000000-0000-0000-0000-0000000000f4'

function entry(overrides: Partial<BlindEntryView['question']> = {}): BlindEntryView {
  return {
    id: ENTRY_ID,
    position: 3,
    label_version: 0,
    latest_label: null,
    question: {
      question_type: 'choice',
      course_scope: 'hs_required',
      stem_text: null,
      options: [
        { label: 'A', text: '' },
        { label: 'B', text: '选项 B 的普通文本' },
      ],
      answer_text: 'x=1',
      solution_text: '代入验证。',
      notes_text: '备注：仅本人可见',
      formulas: [],
      figures: [
        { artifact_id: STEM_FIGURE, path: '题图 1', role: 'stem', option_label: null },
        { artifact_id: OPTION_FIGURE, path: '题图 2', role: 'stem', option_label: 'A' },
        { artifact_id: UNKNOWN_FIGURE, path: '题图 3', role: null, option_label: null },
        { artifact_id: SOLUTION_FIGURE, path: '题图 4', role: 'solution', option_label: null },
      ],
      ...overrides,
    },
  }
}

it('纯图题干与选项 A 图各归其位，选项图不在题干网格重复', () => {
  render(<BlindQuestion setId={SET_ID} entry={entry()} />)

  expect(screen.getByAltText('题图 1')).toBeInTheDocument()
  expect(screen.getByAltText('选项 A 配图')).toBeInTheDocument()
  // 选项图只挂在选项区，不能同时出现在题干网格。
  expect(screen.queryByAltText('题图 2')).not.toBeInTheDocument()
  expect(screen.queryByText('选项内容缺失')).not.toBeInTheDocument()
  expect(screen.getByText('选项 B 的普通文本')).toBeInTheDocument()
})

it('未知归属图单列一次，不重复挂到题干或选项', () => {
  render(<BlindQuestion setId={SET_ID} entry={entry()} />)

  expect(screen.getAllByAltText('题图 3')).toHaveLength(1)
  // 解答图只在展开后出现，不应混入题干网格。
  expect(screen.queryByAltText('题图 4')).not.toBeInTheDocument()
})

it('答案与解析默认折叠，可展开再收起', () => {
  render(<BlindQuestion setId={SET_ID} entry={entry()} />)

  expect(screen.queryByText('x=1')).not.toBeInTheDocument()
  expect(screen.queryByText('代入验证。')).not.toBeInTheDocument()

  fireEvent.click(screen.getByRole('button', { name: /展开/ }))
  expect(screen.getByText('x=1')).toBeInTheDocument()
  expect(screen.getByText('代入验证。')).toBeInTheDocument()
  expect(screen.getByAltText('题图 4')).toBeInTheDocument()

  fireEvent.click(screen.getByRole('button', { name: /收起/ }))
  expect(screen.queryByText('代入验证。')).not.toBeInTheDocument()
})

it('不渲染原题号、来源按钮或私字段', () => {
  render(<BlindQuestion setId={SET_ID} entry={entry()} />)

  expect(screen.getByText('备注：仅本人可见')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /来源|原题|查看原题|题号/ })).not.toBeInTheDocument()
  expect(screen.queryByRole('link', { name: /来源|原题|查看原题/ })).not.toBeInTheDocument()
  expect(screen.queryByText(/difficulty_score|source_question_id|LEAK_/)).not.toBeInTheDocument()
})


it('重复的显式选项标签不误绑配图，配图转入归属未确认', () => {
  render(
    <BlindQuestion
      setId={SET_ID}
      entry={entry({
        options: [
          { label: 'A', text: '' },
          { label: 'A', text: '重复标签的选项' },
        ],
        figures: [{ artifact_id: OPTION_FIGURE, path: '题图 2', role: 'stem', option_label: 'A' }],
      })}
    />,
  )

  expect(screen.queryByAltText('选项 A 配图')).not.toBeInTheDocument()
  expect(screen.getByText('以下配图归属尚未确认，单列供人工核对。')).toBeInTheDocument()
  expect(screen.getAllByAltText('题图 2')).toHaveLength(1)
  expect(screen.getByText('重复标签的选项')).toBeInTheDocument()
})
