// 模块职责：前端自动化测试（frontend/tests/unit/question-preview.test.ts）。

import { describe, expect, it } from 'vitest'

import { questionPreview } from '../../src/lib/view-models/question-preview'

describe('questionPreview', () => {
  it('keeps the complete formula and blank while omitting imported answer sections', () => {
    const stem = '已知 $\\frac{x}{x-1}<0$，解集为 \\_\\_\\_\\_。\n## 【知识点】分式不等式\n【答案】(0, 1)'

    expect(questionPreview(stem)).toBe('已知 $\\frac{x}{x-1}<0$，解集为 \\_\\_\\_\\_。')
  })

  it('removes source markers and replaces raw figure or table markup with readable hints', () => {
    const stem = '```txt\n【题目标记】题目 1\n```\n观察下图：![](images/a.jpg)\n<table><tr><td>1</td></tr></table>'

    expect(questionPreview(stem)).toBe('观察下图： [题图]\n[表格]')
  })
})
