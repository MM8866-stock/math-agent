// 模块职责：前端自动化测试（frontend/tests/msw/server.ts）。

import { setupServer } from 'msw/node'
import { handlers } from './handlers'

export const server = setupServer(...handlers)
