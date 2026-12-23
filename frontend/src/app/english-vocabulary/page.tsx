import type { Metadata } from 'next'
import { VocabularyLookup } from '@/features/english-vocabulary/VocabularyLookup'

export const metadata: Metadata = { title: '英语词汇' }

export default function EnglishVocabularyPage() {
  return <VocabularyLookup />
}
