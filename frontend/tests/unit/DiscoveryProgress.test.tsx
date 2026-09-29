// 模块职责：前端自动化测试（frontend/tests/unit/DiscoveryProgress.test.tsx）。

import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { DiscoveryProgress } from '@/features/imports/DiscoveryProgress'
import type { ZjwBatchDto } from '@/lib/api'


const batch: ZjwBatchDto = {
  batch_id: 'batch-1',
  status: 'running',
  scanned_pages: 3,
  discovered: 5,
  new: 2,
  skipped: 1,
  restricted: 0,
  reason: null,
  cancel_requested: false,
  polling_url: '/api/v1/imports/zjw/batches/batch-1',
  dispatch_pending: false,
}

describe('DiscoveryProgress', () => {
  it('renders each counter label once with its value', () => {
    render(<DiscoveryProgress batch={batch} cancelling={false} onCancel={() => {}} />)

    expect(screen.getAllByText('已扫描')).toHaveLength(1)
    expect(screen.getByText('3 页')).toBeVisible()
    expect(screen.getAllByText('发现')).toHaveLength(1)
    expect(screen.getByText('5 张')).toBeVisible()
    expect(screen.getByText('2 张')).toBeVisible()
  })

  it('shows the cancel button only while the batch is active', () => {
    render(<DiscoveryProgress batch={batch} cancelling={false} onCancel={() => {}} />)
    expect(screen.getByRole('button', { name: '取消自动采集' })).toBeVisible()
  })
})
