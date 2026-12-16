// 模块职责：在单题详情页只读展示已导入的有效 AI（试评）解析，不重复展示题干选项与原解析文本。
'use client'

import { useId } from 'react'

import { QuestionContent } from '@/components/QuestionContent'
import { Explanation } from '@/features/papers/Explanation'
import type { PaperPilotSolution } from '@/lib/api'

/** 展示单题命中的导入 AI 解析（答案、思路点睛、步骤、验算、易错点与修订），不重复原文。 */
export function ImportedPilotSolution({ pilot }: { pilot: PaperPilotSolution }) {
  const id = useId()
  const reviewReasons = pilot.review_reasons ?? []
  const catalogGap = pilot.review_owner === '目录缺项'
  const pendingReview = !catalogGap && Boolean(pilot.review_owner || reviewReasons.length)
  const meta = [pilot.batch, pilot.n ? `批内序号 ${pilot.n}` : null, `v${pilot.version}`].filter(Boolean).join(' · ')

  return (
    <div className="question-math-layout min-w-0 space-y-4 text-[15px] leading-[1.9] text-[#192d3d] [overflow-wrap:anywhere] sm:text-base">
      {(pilot.review_owner || reviewReasons.length > 0) && (
        <div className={`space-y-1.5 rounded-lg p-3.5 text-sm ${catalogGap ? 'bg-[#f0f5fb] text-[#192d3d]' : 'bg-[#fff3e3] text-[#965317]'}`}>
          {pilot.review_owner && <p className="font-semibold">{pilot.review_owner}</p>}
          {reviewReasons.map((text, index) => (
            <QuestionContent key={index} text={text} className="leading-6" />
          ))}
          {catalogGap && <p className="text-xs text-[#627585]">仅知识点映射待补，不属于原题问题。</p>}
        </div>
      )}

      <Explanation pilot={pilot} id={id} pending={pendingReview} />

      {meta && <p className="text-xs text-[#627585]">导入 AI 解析 · {meta}</p>}
    </div>
  )
}
