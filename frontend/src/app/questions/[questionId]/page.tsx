import { QuestionDetail } from '@/features/questions/QuestionDetail'


export default async function QuestionPage({
  params,
}: {
  params: Promise<{ questionId: string }>
}) {
  const { questionId } = await params
  return <QuestionDetail questionId={questionId} />
}
