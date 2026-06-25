export type ImportStep = 'mineru' | 'split' | 'classify'

export const IMPORT_STEP_ORDER: ImportStep[] = ['mineru', 'split', 'classify']

// 三阶段导入页共用这份元信息，保证路由、状态筛选和重试参数一处维护。
export const IMPORT_STEP_META: Record<
  ImportStep,
  {
    label: string
    description: string
    route: string
    parseStatuses: string[]
    targetStep: ImportStep
    retryFrom: ImportStep
  }
> = {
  mineru: {
    label: 'MinerU 解析',
    description: '先把文档统一转成结构化 Markdown 与页块。',
    route: '/import/mineru',
    parseStatuses: ['uploaded', 'preprocessing', 'parsing', 'normalizing'],
    targetStep: 'mineru',
    retryFrom: 'mineru',
  },
  split: {
    label: '切题',
    description: '在已有 Markdown 基础上识别题目边界并生成草稿。',
    route: '/import/split',
    parseStatuses: ['splitting'],
    targetStep: 'split',
    retryFrom: 'split',
  },
  classify: {
    label: '分类',
    description: '基于草稿补齐知识点与难度，完成后进入审核。',
    route: '/import/classify',
    parseStatuses: ['classifying', 'review_pending'],
    targetStep: 'classify',
    retryFrom: 'classify',
  },
}
