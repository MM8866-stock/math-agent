import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import UploadPage from '@/app/page'

describe('UploadPage', () => {
  it('renders a dedicated file picker trigger', () => {
    render(<UploadPage />)

    expect(screen.getByRole('button', { name: '选择文件' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '选择文件夹' })).toBeInTheDocument()
  })

  it('clicking file button triggers file input exactly once', () => {
    const clickSpy = vi
      .spyOn(HTMLInputElement.prototype, 'click')
      .mockImplementation(() => {})

    render(<UploadPage />)

    fireEvent.click(screen.getByRole('button', { name: '选择文件' }))

    expect(clickSpy).toHaveBeenCalledTimes(1)
    clickSpy.mockRestore()
  })
})
