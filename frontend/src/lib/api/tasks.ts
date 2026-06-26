import { api } from './client'
import type { TaskStatus } from './types'

/**
 * 查询异步任务进度。
 *
 * 参数:
 * taskId: 任务编号。
 *
 * 返回:
 * 总状态、当前阶段、三阶段进度和细粒度处理数量。
 */
export async function getTaskStatus(taskId: string) {
  // 任务轮询返回三阶段 steps 和细粒度 item 进度，是导入页进度条的数据源。
  const { data } = await api.get<TaskStatus>(`/tasks/${taskId}`)
  return data
}
