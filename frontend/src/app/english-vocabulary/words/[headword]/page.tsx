import type { Metadata } from 'next'
import { WordFamily } from '@/features/english-vocabulary/WordFamily'

export const metadata: Metadata = { title: '词族详情 · 英语词汇' }

export default async function WordFamilyPage({ params, searchParams }: {
  params: Promise<{ headword: string }>
  searchParams: Promise<Record<string, string | string[] | undefined>>
}) {
  const { headword } = await params
  const query = await searchParams
  const value = (key: string) => typeof query[key] === 'string' ? query[key] : ''
  const level = value('exclude_level')
  return <WordFamily key={headword} headword={headword} initial={{
    year_from: value('year_from'), year_to: value('year_to'), english_question_kind: value('english_question_kind'),
    tested_only: value('tested_only') === 'true', category: value('category'),
    exclude_level: level === 'primary' || level === 'junior' ? level : 'none',
  }} />
}
