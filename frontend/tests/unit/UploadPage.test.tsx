import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import UploadPage from '@/app/page'

describe('UploadPage', () => {
  it('renders import and review entrances', () => {
    render(<UploadPage />)

    expect(screen.getByRole('link', { name: '进入 MinerU 解析' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '进入审核页' })).toBeInTheDocument()
  })

  it('renders stage entrances', () => {
    render(<UploadPage />)

    expect(screen.getByRole('link', { name: '进入切题阶段' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '进入分类阶段' })).toBeInTheDocument()
  })
})
