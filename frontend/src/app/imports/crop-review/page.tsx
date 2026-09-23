'use client'

import { useSearchParams } from 'next/navigation'

import { CropReviewDemo } from '@/features/imports/crop-review/CropReviewDemo'
import { CropReviewJob } from '@/features/imports/crop-review/CropReviewJob'

export default function CropReviewPage() {
  const jobId = useSearchParams().get('job')
  if (jobId) return <CropReviewJob jobId={jobId} />
  return <CropReviewDemo />
}
