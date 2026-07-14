import { PaperDetail } from '@/features/papers/PaperDetail'


export default async function PaperPage({
  params,
}: {
  params: Promise<{ paperId: string }>
}) {
  const { paperId } = await params
  return <PaperDetail paperId={paperId} />
}
