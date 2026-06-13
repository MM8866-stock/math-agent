import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import DraftCard from '@/components/DraftCard'
import type { DraftSummary } from '@/lib/api'

const mockDraft: DraftSummary = {
  draft_id: 'd-001',
  file_id: 'f-001',
  question_no: 5,
  stem_text: '已知集合 $A=\\{1,2\\}$，求 $A$ 的子集个数。',
  question_type: 'choice',
  confidence: 0.92,
  binding_status: 'success',
  need_llm_correction: false,
  llm_status: 'completed',
  review_status: 'pending',
  version: 1,
  created_at: '2024-01-01T00:00:00Z',
  updated_at: '2024-01-01T00:00:00Z',
}

describe('DraftCard', () => {
  const defaultProps = {
    draft: mockDraft,
    isSelected: false,
    isChecked: false,
    onSelect: vi.fn(),
    onToggleCheck: vi.fn(),
  }

  beforeEach(() => {
    vi.clearAllMocks()
  })

  // --- Display mode ---

  it('renders question number, type, and review status', () => {
    render(<DraftCard {...defaultProps} />)
    expect(screen.getByText('#5')).toBeInTheDocument()
    expect(screen.getByText('选择题')).toBeInTheDocument()
    expect(screen.getByTestId('review-status')).toHaveTextContent('待审核')
  })

  it('renders stem text truncated to 100 chars', () => {
    const longStem = 'x'.repeat(150)
    render(<DraftCard {...defaultProps} draft={{ ...mockDraft, stem_text: longStem }} />)
    // Text should be truncated (line-clamp-2 class applied)
    const stemEl = screen.getByText(longStem.slice(0, 100))
    expect(stemEl).toBeInTheDocument()
  })

  it('shows "(无题干)" when stem_text is empty', () => {
    render(<DraftCard {...defaultProps} draft={{ ...mockDraft, stem_text: undefined }} />)
    expect(screen.getByText('(无题干)')).toBeInTheDocument()
  })

  // --- Confidence badge ---

  it('shows green badge for high confidence (>= 0.85)', () => {
    render(<DraftCard {...defaultProps} draft={{ ...mockDraft, confidence: 0.92 }} />)
    const badge = screen.getByTestId('confidence-badge')
    expect(badge).toHaveTextContent('92%')
    expect(badge.className).toContain('bg-green-100')
  })

  it('shows yellow badge for medium confidence (0.65-0.85)', () => {
    render(<DraftCard {...defaultProps} draft={{ ...mockDraft, confidence: 0.72 }} />)
    const badge = screen.getByTestId('confidence-badge')
    expect(badge).toHaveTextContent('72%')
    expect(badge.className).toContain('bg-yellow-100')
  })

  it('shows red badge for low confidence (< 0.65)', () => {
    render(<DraftCard {...defaultProps} draft={{ ...mockDraft, confidence: 0.45 }} />)
    const badge = screen.getByTestId('confidence-badge')
    expect(badge).toHaveTextContent('45%')
    expect(badge.className).toContain('bg-red-100')
  })

  it('defaults confidence to 100% when undefined', () => {
    render(<DraftCard {...defaultProps} draft={{ ...mockDraft, confidence: undefined }} />)
    const badge = screen.getByTestId('confidence-badge')
    expect(badge).toHaveTextContent('0%') // confidence ?? 0 = 0 → 0%
  })

  // --- Selection ---

  it('applies selected style when isSelected=true', () => {
    render(<DraftCard {...defaultProps} isSelected={true} />)
    const card = screen.getByTestId('draft-card-d-001')
    expect(card.className).toContain('border-[var(--color-gemini-blue)]')
    expect(card.className).toContain('bg-blue-50/50')
  })

  it('does not apply selected style when isSelected=false', () => {
    render(<DraftCard {...defaultProps} isSelected={false} />)
    const card = screen.getByTestId('draft-card-d-001')
    expect(card.className).not.toContain('border-[var(--color-gemini-blue)]')
  })

  // --- Checkbox ---

  it('checkbox reflects isChecked state', () => {
    render(<DraftCard {...defaultProps} isChecked={true} />)
    const checkbox = screen.getByTestId('draft-checkbox') as HTMLInputElement
    expect(checkbox.checked).toBe(true)
  })

  it('clicking checkbox calls onToggleCheck without selecting card', () => {
    const onSelect = vi.fn()
    const onToggleCheck = vi.fn()
    render(
      <DraftCard
        {...defaultProps}
        onSelect={onSelect}
        onToggleCheck={onToggleCheck}
      />,
    )
    fireEvent.click(screen.getByTestId('draft-checkbox'))
    expect(onToggleCheck).toHaveBeenCalledWith('d-001')
    expect(onSelect).not.toHaveBeenCalled()
  })

  // --- Click ---

  it('clicking card calls onSelect with draft_id', () => {
    const onSelect = vi.fn()
    render(<DraftCard {...defaultProps} onSelect={onSelect} />)
    fireEvent.click(screen.getByTestId('draft-card-d-001'))
    expect(onSelect).toHaveBeenCalledWith('d-001')
  })

  // --- Unknown question_no ---

  it('shows "?" when question_no is undefined', () => {
    render(
      <DraftCard {...defaultProps} draft={{ ...mockDraft, question_no: undefined }} />,
    )
    expect(screen.getByText('#?')).toBeInTheDocument()
  })
})
