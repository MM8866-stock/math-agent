# 前端目录结构

> 本文记录 Next.js App Router 前端的顶层分层职责，具体子域列表直接以 `frontend/src/` 源码为准。界面层禁止直连默认 `axios` 导入已由 `frontend/eslint.config.mjs` 强制。

## 顶层分层职责

| 路径 | 职责边界 |
|---|---|
| `frontend/src/app/` | Next.js 路由页面、根布局、`globals.css` 与 `favicon.ico`；路由页仅作薄壳挂载 `src/features/` 业务组件 |
| `frontend/src/features/` | 按业务域组织的交互页面、专用子组件、专用钩子、展示转换与功能样式 |
| `frontend/src/components/` | 确认跨多个业务域复用的基础 UI 组件；仅单一功能使用的组件留在对应 `features/` 目录 |
| `frontend/src/lib/api/` | 分域 API 客户端、同源运行时基址（`runtime.ts`）与共享 DTO（`types.ts` 经 `index.ts` 导出） |
| `frontend/src/lib/auth/` | 浏览器认证状态（`AuthProvider`、`useCurrentUser`）、安装标识与角色类型 |
| `frontend/src/lib/hooks/` | 跨功能复用的异步生命周期钩子（如 `usePolling`、`useLatestRequest`） |
| `frontend/src/lib/view-models/` | 接口数据到界面文案/状态的共享适配器（如 `errors.ts`） |

## 命名与静态资源约定

- React 组件文件采用 `PascalCase` 且以具名导出为主；自定义钩子文件与导出名保持 `useXxx` 一致；API 领域模块采用小写文件名。
- 站点图标沿用 `src/app/favicon.ico`，当前仓库无 `public/` 静态目录；确需根路径公开静态文件时先确认再引入。
