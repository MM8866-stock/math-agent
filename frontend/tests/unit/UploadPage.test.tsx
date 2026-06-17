import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import UploadPage from '@/app/page'

describe('UploadPage', () => {
  it('renders a dedicated file picker trigger', () => {
    render(<UploadPage />)

    expect(screen.getByRole('button', { name: '选择文件' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '选择文件夹' })).toBeInTheDocument()
  })
})
