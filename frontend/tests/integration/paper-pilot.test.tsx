/** 试卷详情试评层：全为虚构题目。正常详情仍调用原来的试卷接口。 */
import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'

import { PaperDetail } from '@/features/papers/PaperDetail'
import type { PaperPilotSolution } from '@/features/papers/PaperPilot'
import { renderAsAdministrator } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const source = 'http://localhost:3000/api/v1/papers/fable'
const ordinary = {
  question_id: 'plain', question_number: 700, source_order: 1, question_no: '甲',
  question_type: 'subjective', stem_text: '没有试评的旧题', quality_status: 'active',
  candidate_id: null, candidate_status: null, duplicate_of_question_id: null,
  has_zjw_annotated_source: false, solution_source_id: null,
}

function pilot(overrides: Partial<PaperPilotSolution> = {}): PaperPilotSolution {
  return {
    batch: '演示卷试评', n: 301, version: 2,
    answer: '自拟答案', entry: '从两边着手', steps: ['先比较系数', '再代入样本'],
    verification: '检查边界', pitfall: '警惕误约分', recheck: '逐项比较无误',
    knowledge: [{ name: '测试知识点', role: 'core', note: '来自第一步' }],
    methods: [{ name: '虚构方法', note: '检验边界' }],
    difficulty: Array.from({ length: 8 }, (_, i) => ({
      key: 'dim-' + i, name: '维度' + i, level: i === 0 ? 'L0' : 'L2',
      score: i === 0 ? 0 : 5, max_score: 10, note: '依据' + i, evidence_ref: i === 0 ? 'step:2' : 'step:1',
    })),
    score: 35, correction: null, review_owner: null, review_reasons: [],
    options_json: null, answer_text: null, solution_text: null, figures: [],
    ...overrides,
  }
}

function row(order: number, overrides: Partial<PaperPilotSolution> = {}) {
  return {
    ...ordinary, candidate_id: 'shared-candidate', question_id: 'shared', source_order: order, question_no: '卷-' + order,
    stem_text: '演示题干' + order, solution_source_id: 'src-' + order, has_zjw_annotated_source: true,
    pilot_solution: pilot(overrides),
  }
}

async function launch(items: unknown[]) {
  server.use(
    http.get(source, () => HttpResponse.json({
      id: 'fable', paper_title: '虚构试卷', source_provider: 'local_upload', version: 1,
      created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z', subject: 'math',
    })),
    http.get(source + '/questions', () => HttpResponse.json({ items })),
    http.get(source + '/audit-events', () => HttpResponse.json({ items: [] })),
    http.get(source + '/processing-history', () => HttpResponse.json({ items: [] })),
  )
  const user = userEvent.setup()
  renderAsAdministrator(<PaperDetail paperId="fable" />)
  await screen.findByRole('heading', { name: '虚构试卷' })
  return user
}

describe('试卷详情中的逐题试评', () => {
  it('未匹配的试卷保持原入口，不显示试评导航', async () => {
    await launch([ordinary, { ...ordinary, question_id: 'null', stem_text: '显式空值', pilot_solution: null }])
    expect(screen.getByRole('link', { name: '没有试评的旧题' })).toHaveAttribute('href', '/questions/plain?fromPaper=fable&sourceOrder=1')
    expect(screen.getByRole('link', { name: '显式空值' })).toBeVisible()
    expect(screen.queryByRole('navigation', { name: '试评题导航' })).not.toBeInTheDocument()
  })

  it('原位展示匹配题，按原卷出现位置切换，保留复用题不同的原解析与 AI 路由', async () => {
    const user = await launch([ordinary, row(2), row(4, { answer: '另一份答案', n: 500 })])
    expect(screen.getByText('自拟答案')).toBeVisible()
    expect(screen.getByText('另一份答案')).toBeVisible()
    expect(screen.getAllByText('试评 · 未定稿')).toHaveLength(2)
    expect(screen.queryByText('先比较系数')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /只看试评/ }))
    expect(screen.queryByText('没有试评的旧题')).not.toBeInTheDocument()
    expect(screen.getByText('先比较系数')).toBeVisible()
    expect(screen.getByRole('button', { name: '上一道试评题' })).toBeDisabled()
    expect(screen.getByRole('link', { name: '原解析（组卷网）' })).toHaveAttribute('href', '/questions/shared?fromPaper=fable&sourceOrder=2&solutionSourceId=src-2&solutionView=original')
    await user.click(screen.getByRole('button', { name: '下一道试评题' }))
    expect(screen.getByText('另一份答案')).toBeVisible()
    expect(screen.getByRole('link', { name: 'AI 生成解析' })).toHaveAttribute('href', '/questions/shared?fromPaper=fable&sourceOrder=4&solutionSourceId=src-4&solutionView=ai')
    expect(screen.getByRole('button', { name: '下一道试评题' })).toBeDisabled()
    await user.selectOptions(screen.getByRole('combobox', { name: '跳到试评题号' }), '原卷题号 卷-2')
    expect(screen.getByText('自拟答案')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '返回全部题目' }))
    expect(screen.getByText('没有试评的旧题')).toBeVisible()
  })

  it('优先展示修订，保留未核原题、完整公式表格和分步证据；原文折叠，图按归属取受保护接口', async () => {
    const figure = { artifact_id: 'stem', role: 'stem' as const, path: 'sample' }
    const user = await launch([{ ...row(3, {
      answer_text: '原答案样本', solution_text: '修订前的原文',
      review_owner: '原题·仅核题首文字', review_reasons: ['核对题首是否漏字'],
      correction: { title: '修正符号', problem: '漏写斜线', fix: '补回不等号', explanation: '修复后 $x\\ne0$。', verification: '重新代入' },
      options_json: { options: [{ label: 'A', text: '' }, { label: 'B', text: '选项乙' }] },
      figures: [figure, { ...figure, artifact_id: 'opt', option_label: 'A' },
        { ...figure, artifact_id: 'repeat', duplicate_of: 'stem' },
        { ...figure, artifact_id: 'sol', role: 'solution' }, { ...figure, artifact_id: 'loose', role: null }],
    }), stem_text: '示例表格\n\n|表头一|表头二|\n|---|---|\n|数甲|数乙|\n\n末尾文字' }])
    expect(screen.getByRole('table')).toHaveTextContent('数乙')
    expect(screen.getByText('核对题首是否漏字')).toBeVisible()
    expect(screen.getByText('解析已修订')).toBeVisible()
    const images = document.querySelectorAll('img')
    expect(images).toHaveLength(3)
    expect(screen.getByRole('img', { name: '题干配图 1' })).toHaveAttribute('src', '/api/v1/questions/shared/figures/stem')
    expect(screen.getByRole('img', { name: '选项 A 配图' })).toHaveAttribute('src', '/api/v1/questions/shared/figures/opt')
    expect(screen.getByRole('img', { name: '未分类配图 1' })).toHaveAttribute('src', '/api/v1/questions/shared/figures/loose')
    await user.click(screen.getByRole('button', { name: /查看修订解析/ }))
    const revised = screen.getByRole('region', { name: '修订解析' })
    expect(within(revised).getByText('重新代入')).toBeVisible()
    expect(revised.querySelector('.katex-mathml')).toHaveTextContent('≠')
    expect(screen.getByText('修订前的原文')).not.toBeVisible()
    expect(screen.queryByText(/未校准估计分/)).not.toBeInTheDocument()
    expect(screen.queryByText(/八维难度/)).not.toBeInTheDocument()
    expect(screen.queryByText(/二次复核/)).not.toBeInTheDocument()
    expect(screen.queryByText('逐项比较无误')).not.toBeInTheDocument()
    await user.click(screen.getByText('题库原答案与解析（仅供对照）'))
    expect(screen.getByText('修订前的原文')).toBeVisible()
    expect(screen.getByRole('img', { name: '解析配图 1' })).toHaveAttribute('src', '/api/v1/questions/shared/figures/sol')
    for (const text of ['测试知识点', '虚构方法', '检查边界', '警惕误约分']) {
      expect(screen.getByText(text)).toBeVisible()
    }
    expect(screen.queryByRole('meter')).not.toBeInTheDocument()
    expect(screen.queryByText('维度0')).not.toBeInTheDocument()
    expect(screen.getByText('再代入样本')).toBeVisible()
  })

  it.each([
    ['选项缺失', null],
    ['标签不符', { options: [{ label: 'A', text: '示例选项' }] }],
    ['标签重复', { options: [{ label: 'B', text: '示例甲' }, { label: 'B', text: '示例乙' }] }],
  ])('选项配图在%s时只显示在待确认区域，不丢失或混入题干', async (_, options) => {
    const figure = { artifact_id: 'loose-option', path: 'option', role: 'stem' as const, option_label: 'B' }
    await launch([row(3, {
      options_json: options, figures: [figure, { ...figure, artifact_id: 'repeat', duplicate_of: 'loose-option' }],
    })])
    expect(screen.getByText('选项归属待确认')).toBeVisible()
    const group = screen.getByRole('region', { name: '待确认选项配图' })
    expect(within(group).getByRole('img')).toHaveAttribute('src', '/api/v1/questions/shared/figures/loose-option')
    expect(screen.getByText('原标注：选项 B')).toBeVisible()
    expect(screen.getAllByRole('img')).toHaveLength(1)
    expect(screen.queryByRole('region', { name: '题干配图' })).not.toBeInTheDocument()
  })

  it('目录缺项不冒充原题错误，未知维度与总分不补零，无可核原解时不宣称一致', async () => {
    const user = await launch([row(5, {
      answer: '', steps: [], score: null, review_owner: '目录缺项', review_reasons: ['缺少目录条目'],
      difficulty: [{ key: 'u', name: '待核维度', level: null, score: null, max_score: 12, note: '缺条件', evidence_ref: '' }],
    })])
    expect(screen.getByText('材料不足，暂不能确定答案。')).toBeVisible()
    expect(screen.queryByText('待核分')).not.toBeInTheDocument()
    expect(screen.queryByText('试评答案 · 原题待核')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /查看分步解析/ }))
    expect(screen.getByText(/未附可核对的题库原答案/)).toBeVisible()
    expect(screen.queryByText('待核维度')).not.toBeInTheDocument()
    expect(screen.queryByText('— / 12')).not.toBeInTheDocument()
    expect(screen.queryByRole('meter')).not.toBeInTheDocument()
  })

  it('思路点睛与步骤重复时隐藏，不重复时展示', async () => {
    const user = await launch([
      row(6, { entry: '先比较系数', steps: ['先比较系数', '再代入样本'] }),
      row(7, { entry: '先观察常数项符号', steps: ['第一步展开', '第二步合并'] }),
    ])
    await user.click(screen.getByRole('button', { name: /只看试评/ }))
    expect(screen.queryByText('思路点睛')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '下一道试评题' }))
    expect(screen.getByText('思路点睛')).toBeVisible()
    expect(screen.getByText('先观察常数项符号')).toBeVisible()
  })
})
