// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/auth/types.ts）。

export type UserRole = 'admin' | 'user'

export interface CurrentUser {
  id?: string
  name?: string
  role: UserRole
}
