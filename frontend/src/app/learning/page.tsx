import type { Metadata } from 'next'
import { LearningPage } from '@/features/learning/LearningPage'

export const metadata: Metadata = { title: '学情分析' }

export default function Page() {
  return <LearningPage />
}
