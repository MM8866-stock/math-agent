import type { Metadata } from 'next'
import { VocabularyWorkspace } from '@/features/english-vocabulary/VocabularyWorkspace'

export const metadata: Metadata = { title: '英语词汇' }

export default function EnglishVocabularyPage() {
  return <VocabularyWorkspace />
}
