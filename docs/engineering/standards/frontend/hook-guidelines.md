# 钩子规范

> `react-hooks/rules-of-hooks`、`react-hooks/exhaustive-deps` 与 `react-hooks/set-state-in-effect` 均已由 `frontend/eslint.config.mjs` 强制；本文仅保留本项目的取数与异步生命周期约定。

## 项目取数约定

- 项目**未引入 React Query、SWR** 等服务端状态库；接口请求通过 `frontend/src/lib/api/` 领域函数发出，页面/功能组件自行管理加载、空态与错误结果，错误翻译统一使用 `toErrorView`。
- **后台轮询**：统一使用 `frontend/src/lib/hooks/usePolling.ts`（支持页面隐藏暂停、失败退避与卸载清理），不各自手写长期 `setInterval`。约定：`tick` 返回 `false` 或抛错触发退避，返回 `true` 或 `void` 视为成功，并在终态停止轮询。
- **并发请求竞态**：搜索、分页或快速切换详情时，使用 `frontend/src/lib/hooks/useLatestRequest.ts` 或请求序号丢弃过期响应，防止旧请求覆盖新选择。

## 钩子放置与边界

- 跨功能复用钩子放 `frontend/src/lib/hooks/`，单功能专用钩子留在对应 `frontend/src/features/` 目录。
- 钩子仅封装状态逻辑或浏览器生命周期，不把整页业务决策塞进单一通用钩子；可由已有状态直接推导的值不额外存 `useState`。
- 副作用必须清理定时器、订阅与失效回调；请求失败须向用户展示可行动中文提示，不直接渲染原始 Axios 异常对象。
