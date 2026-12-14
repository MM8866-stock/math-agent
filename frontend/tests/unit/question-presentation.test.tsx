import { describe, expect, it } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { questionPresentation } from '@/components/QuestionPresentation'
import { QuestionFigures } from '@/components/QuestionContent'
import { parseQuestionSnapshot } from '@/features/paper-composer/snapshot'
import { SnapshotQuestion } from '@/features/paper-composer/SnapshotQuestion'
import { savedRich } from '../paper-composer-fixtures'

const stemId = '00000000-0000-0000-0000-0000000000f1'
const solutionId = '00000000-0000-0000-0000-0000000000f4'
const declared = { field: 'stem_text', quote: '（1）观察图 2。', artifact_id: stemId, label: '图 2', mode: 'place' }
const solution = { field: 'solution_text', quote: '添加辅助线，如图 3。', artifact_id: solutionId, label: '图 3', mode: 'place' }
const citation = { ...declared, mode: 'cite', field: 'solution_text', quote: '先参看图 2。' }
const layout = {
  schema: 'pdf-links-v1',
  anchors: [citation, solution, declared, { ...declared, mode: 'cite', quote: '（2）仍用图 2。' }],
  sections: [
    { field: 'notes_text', kind: 'teaching', quote: '【分析】课堂拓展' },
    { field: 'solution_text', kind: 'solution_step', quote: '【分析】证明如下。' },
  ],
}
const data = {
  stem_text: '（1）观察图 2。（2）仍用图 2。',
  solution_text: '先参看图 2。添加辅助线，如图 3。【分析】证明如下。',
  notes_text: '【分析】课堂拓展',
  content_provenance: { presentation: layout },
}

describe('明确图文关联与教学来源', () => {
  it('组卷按快照身份将题图放在小问后，后续引用不重排；学生题面不带教师部分', () => {
    const item = savedRich.items[0]
    const { container } = render(<SnapshotQuestion paperId={savedRich.id} item={{ ...item, snapshot: { ...item.snapshot, ...data } }} state="saved" />)
    const image = screen.getByRole('img', { name: '图 2' })
    expect(image).toHaveAttribute('src', `/api/v1/composed-papers/${savedRich.id}/items/${item.id}/figures/${stemId}`)
    expect(screen.getByText(declared.quote).compareDocumentPosition(image) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(image.compareDocumentPosition(screen.getByText('（2）仍用图 2。')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.queryByText(/辅助线|教学材料|课堂拓展|证明如下/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '答案与解析' }))
    expect(screen.getAllByRole('img', { name: '图 2' })).toHaveLength(1)
    expect(screen.getAllByText('引用：图 2')).toHaveLength(2)
    expect(screen.getByRole('img', { name: '图 3' })).toHaveAttribute('src', expect.stringContaining(solutionId))
    expect(screen.getByText('教学材料')).toBeVisible()
    expect(screen.getByText('解析步骤')).toBeVisible()
    expect(screen.getByText('【分析】课堂拓展')).toBeVisible()
    expect(screen.getByText('【分析】证明如下。')).toBeVisible()
    expect(container.querySelector('[data-student-question-content]')).not.toHaveTextContent(/辅助线|教学材料|课堂拓展|证明如下/)
  })

  it.each([
    ['失去唯一性', declared.quote + declared.quote, declared],
    ['引文不存在', '旧题面', declared],
    ['资产来自其他题', declared.quote, { ...declared, artifact_id: solutionId }],
    ['截断公式', '先求 $x+y$ 再计算', { ...declared, quote: '先求 $x', label: null }],
    ['表格内部', '<table><tr><td>见图 2</td></tr></table>', { ...declared, quote: '见图 2' }],
    ['图号前缀', '如图10，已知。', { ...declared, quote: '如图10，已知。', label: '图1' }],
    ['引文截断图号', '如图10，已知。', { ...declared, quote: '如图1', label: '图1' }],
    ['无标签引文截断图号', '如图 １０，已知。', { ...declared, quote: '如图 １', label: null }],
    ['引文从图号内部开始', '如图（甲），已知。', { ...declared, quote: '甲），已知。', label: null }],
    ['引文截断另一图号', '见图1和图2-3。', { ...declared, quote: '见图1和图2', label: '图1' }],
    ['图号非原文', declared.quote, { ...declared, label: '图 1' }],
  ] as const)('%s时保留整段原文和原有分区', (_name, text, anchor) => {
    const model = questionPresentation({
      stem_text: text, figures: [{ artifact_id: stemId, path: '原题图', role: 'stem' }],
      content_provenance: { presentation: { ...layout, anchors: [anchor] } },
    }, { resolveUrl: () => 'blob:figure' })
    expect(model.remaining).toHaveLength(1)
    render(<>{model.render('stem_text')}<QuestionFigures value={model.remaining} role="stem" label="题干配图" resolveUrl={() => 'blob:figure'} /></>)
    expect(screen.getByRole('region', { name: '题干配图' })).toBeVisible()
    expect(screen.getAllByRole('img')).toHaveLength(1)
  })

  it('已排除图、选项图、解析图不得通过定位进入学生题干', () => {
    for (const attrs of [{ duplicate_of: solutionId }, { option_label: 'A' }, { role: 'solution' as const }]) {
      const model = questionPresentation({ ...data, figures: [{ artifact_id: stemId, path: '原图', role: 'stem', ...attrs }] },
        { resolveUrl: () => { throw new Error('不应请求任何定位图片') } })
      const { unmount } = render(<>{model.render('stem_text')}</>)
      expect(screen.queryByRole('img')).not.toBeInTheDocument()
      unmount()
    }
  })

  it('组卷快照兼容历史空缺字段并按顺序展示答案、分析、解析与点睛', () => {
    const item = savedRich.items[0]
    expect(parseQuestionSnapshot(item.snapshot)?.analysis).toBeNull()
    expect(parseQuestionSnapshot(item.snapshot)?.keyPoint).toBeNull()
    const enrichedSnapshot = {
      ...item.snapshot,
      ...data,
      analysis_text: '先建系求坐标。',
      key_point_text: '关键在于建立空间直角坐标系。',
    }
    expect(parseQuestionSnapshot(enrichedSnapshot)?.analysis).toBe('先建系求坐标。')
    expect(parseQuestionSnapshot(enrichedSnapshot)?.keyPoint).toBe('关键在于建立空间直角坐标系。')
    render(<SnapshotQuestion paperId={savedRich.id} item={{ ...item, snapshot: enrichedSnapshot }} state="saved" />)
    expect(screen.queryByText(/先建系求坐标|关键在于建立空间直角坐标系/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '答案与解析' }))
    expect(screen.getByRole('region', { name: '分析' })).toHaveTextContent('先建系求坐标。')
    expect(screen.getByRole('region', { name: '点睛' })).toHaveTextContent('关键在于建立空间直角坐标系。')
  })
})
