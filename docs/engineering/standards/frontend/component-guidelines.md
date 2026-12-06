# 组件规范

> `react/jsx-key`、`react/button-has-type`、`jsx-a11y/*`、`no-explicit-any` 与界面层禁默认 `axios` 导入均已由 `frontend/eslint.config.mjs` 强制；本文仅保留静态检查覆盖不到的项目组件约定。

## 边界与职责

- **App Router 边界**：默认编写服务端可用路由页，仅在需要 React 状态、事件或浏览器对象时将具体交互子树标为 `'use client'`，避免把整棵路由树无故客户端化。
- **展示与取数解耦**：接口调用统一走 `frontend/src/lib/api/` 领域函数；状态码/枚举到中文标签或展示文案的转换放入 `frontend/src/lib/view-models/` 或同功能纯函数，不在多个页面各写一套文案映射。
- **属性与状态表达**：组件 props 就近声明明确类型，回调以 `onX` 命名；不用 `""`、`null`、`undefined` 混编多个业务状态。
- **交互反馈**：异步操作须具备加载/禁用、错误提示与成功确认；破坏性或不可逆操作统一走共享确认对话框。

## 样式与无障碍补充

- 常规样式使用 Tailwind CSS 工具类，全局样式放 `frontend/src/app/globals.css`，复杂功能专用样式放对应 `features/` 目录；不为单个组件引入新的 CSS-in-JS 或第三方组件库。
- 动态类名必须使用完整静态字面量或映射表，禁止运行时字符串拼接导致 Tailwind 扫描丢失。
- 除 ESLint `jsx-a11y` 已覆盖项外：对话框须设 `role="dialog"`、`aria-modal` 与关联标题；异步提示用 `role="status"`，需立即处理的错误用 `role="alert"`；不单靠颜色区分状态，保持键盘完整可操作。
