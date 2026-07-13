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
