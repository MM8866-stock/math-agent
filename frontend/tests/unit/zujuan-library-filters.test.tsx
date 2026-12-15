import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { PaperLibraryRow } from '@/features/papers/PaperLibraryRow'
import { QuestionLibraryCard } from '@/features/questions/QuestionLibraryCard'
import { buildPaperFilters, describePaperFilters, EMPTY_PAPER_FILTERS } from '@/lib/view-models/paper-filters'
import { toPaperView } from '@/lib/view-models/papers'
import { toQuestionView } from '@/lib/view-models/questions'

describe('zujuan library filters and cards', () => {
  it('converts year, grade, semester, district, and earlier range into paper filters', () => {
    const built = buildPaperFilters({
      ...EMPTY_PAPER_FILTERS,
      grade: '高二',
      semester: '下学期',
      yearFilter: '2026',
      region: '上海杨浦区',
      school: '控江中学',
      examType: '期中',
    })
    expect(built.error).toBeNull()
    expect(built.params).toMatchObject({
      grade: '高二',
      semester: '下学期',
      exam_year: 2026,
      region: '上海杨浦区',
      school: '控江中学',
      exam_type: '期中',
    })
    expect(built.params?.exam_year_max).toBeUndefined()
    expect(describePaperFilters(built.params!)).toContain('2026年')
    expect(describePaperFilters(built.params!)).toContain('上海杨浦区')
    expect(describePaperFilters(built.params!)).toContain('控江中学')

    const earlier = buildPaperFilters({ ...EMPTY_PAPER_FILTERS, yearFilter: 'earlier' })
    expect(earlier.params?.exam_year).toBeUndefined()
    expect(earlier.params?.exam_year_max).toBe(2019)
  })

  it('renders year and exact shanghai district on PaperLibraryRow and QuestionLibraryCard', () => {
    const paperDto = {
      id: 'p-1',
      paper_title: '上海市控江中学2025-2026学年高二下学期期中数学试题',
      source_provider: 'zjw',
      source_title: null,
      original_filename: null,
      subject: 'math',
      stage: 'high',
      grade: '高二',
      semester: '下学期',
      exam_year: 2026,
      region: '上海杨浦区',
      school: '控江中学',
      exam_type: '期中',
      source_citation: '2026年上海杨浦区期中',
      question_count: 21,
      current_result_job_id: 'j-1',
      version: 1,
      created_at: '2026-12-16T02:00:00+08:00',
      updated_at: '2026-12-16T02:00:00+08:00',
    }
    expect(toPaperView(paperDto).regionLabel).toBe('上海杨浦区')
    expect(toPaperView(paperDto).schoolLabel).toBe('控江中学')

    render(
      <PaperLibraryRow paper={paperDto} selecting={false} selected={false} disabled={false} onToggle={() => {}} />,
    )
    expect(screen.getByText('2026年')).toBeInTheDocument()
    expect(screen.getByText('上海杨浦区')).toBeInTheDocument()
    expect(screen.getByText('控江中学')).toBeInTheDocument()
    expect(screen.getByText('高二下学期')).toBeInTheDocument()

    const questionDto = {
      id: 'q-1',
      question_number: 1,
      question_type: 'choice',
      stem_text: '已知集合 $A=\\{1,2\\}$',
      quality_status: 'active',
      subject: 'math',
      stage: 'high',
      grade: '高二',
      difficulty_score: null,
      difficulty_label: null,
      paper_count: 1,
      sources: [
        {
          paper_id: 'p-1',
          paper_title: paperDto.paper_title,
          source_provider: 'zjw',
          exam_year: 2026,
          region: '上海杨浦区',
          school: '控江中学',
          grade: '高二',
          semester: '下学期',
          exam_type: '期中',
        },
      ],
      version: 1,
      created_at: '2026-12-16T02:00:00+08:00',
      updated_at: '2026-12-16T02:00:00+08:00',
    }
    expect(toQuestionView(questionDto).sources[0].region).toBe('上海杨浦区')
    expect(toQuestionView(questionDto).sources[0].school).toBe('控江中学')

    render(
      <QuestionLibraryCard question={questionDto} selecting={false} selected={false} disabled={false} onToggle={() => {}} />,
    )
    expect(screen.getAllByText('2026年').length).toBeGreaterThanOrEqual(2)
    expect(screen.getAllByText('上海杨浦区').length).toBeGreaterThanOrEqual(2)
    expect(screen.getAllByText('控江中学').length).toBeGreaterThanOrEqual(2)
  })
})
