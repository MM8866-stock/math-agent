// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/auth/useCurrentUser.ts）。
/**
 * 模块职责：提供当前用户信息的 Hook，角色由构建期环境变量决定。
 */

'use client'

import type { CurrentUser, UserRole } from './types'


// 角色来自构建期环境变量，只有显式设为 user 时才降级为普通用户。
function configuredRole(): UserRole {
  return process.env.NEXT_PUBLIC_CURRENT_USER_ROLE === 'user' ? 'user' : 'admin'
}

/** 返回当前用户：角色取自 NEXT_PUBLIC_CURRENT_USER_ROLE，缺省按管理员处理。 */
export function useCurrentUser(): CurrentUser {
  const role = configuredRole()

  return {
    name: role === 'admin' ? '管理员' : '普通用户',
    role,
  }
}
