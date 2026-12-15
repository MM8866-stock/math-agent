import type { ReactNode } from 'react'
import { ReviewListProvider } from '@/features/reviews/PaperReviewCenter'

export default function ReviewsLayout({ children }: { children: ReactNode }) {
  return <ReviewListProvider>{children}</ReviewListProvider>
}
