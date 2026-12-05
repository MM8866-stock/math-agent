// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/auth/types.ts）。
/**
 * 模块职责：前端认证相关的角色与用户类型定义。
 */

/** 用户角色：admin 可访问系统设置，user 只能使用业务页面。 */
export type UserRole = 'admin' | 'user'

/** 当前登录用户信息；id/name 可能缺失，此时由界面按角色给默认展示名。 */
export interface CurrentUser {
  id?: string
  name?: string
  role: UserRole
  expiresAt?: string
  localDevelopment?: boolean
}
