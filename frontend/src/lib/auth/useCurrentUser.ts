'use client'

import { useAuth } from './AuthProvider'
import type { CurrentUser } from './types'

/** 业务子树只在确认身份后挂载，不存在默认角色。 */
export function useCurrentUser(): CurrentUser {
  const { state } = useAuth()
  if (state.status !== 'authenticated') throw new Error('当前用户尚未认证')
  return state.user
}
