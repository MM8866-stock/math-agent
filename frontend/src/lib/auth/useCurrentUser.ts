// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/auth/useCurrentUser.ts）。

'use client'

import type { CurrentUser, UserRole } from './types'


function configuredRole(): UserRole {
  return process.env.NEXT_PUBLIC_CURRENT_USER_ROLE === 'user' ? 'user' : 'admin'
}

export function useCurrentUser(): CurrentUser {
  const role = configuredRole()

  return {
    name: role === 'admin' ? '管理员' : '普通用户',
    role,
  }
}
