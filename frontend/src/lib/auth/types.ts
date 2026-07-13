export type UserRole = 'admin' | 'user'

export interface CurrentUser {
  id?: string
  name?: string
  role: UserRole
}
