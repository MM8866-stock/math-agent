# 质量规范

> 本文记录前端静态检查、构建和界面实现约定。

## 概览

- TypeScript 开启严格模式；ESLint 使用 Next.js Core Web Vitals 和 TypeScript 配置。
- CI 在 `frontend/` 执行 `npm run lint`、`npm run typecheck`（先 `next typegen` 再 `tsc`）、`npm run test`（Vitest）、浏览器安装标识原语检查（`node scripts/check-installation-browser.mjs`）与 `npm run build`（含客户端产物检查），并校验 `scripts/zjw` 锁定 Playwright `1.60.0`（以 `.github/workflows/ci.yml` 为准）。
- 修改前端交互、状态流转或 API 客户端时，同步补充并运行相关单测/集成测试，并遵循根 `AGENTS.md` 的 Next.js 版本文档查阅与小步提交约定。
- 功能实现遵循 Next.js 路由、`features` 业务分层和现有接口/界面模型边界；详见[前端目录结构](./directory-structure.md)。

## 禁止模式

- 使用 `any`、非空断言或双重类型断言掩盖类型问题；不可信数据先按 `unknown` 处理并检查。
- 在页面组件重复拼接接口地址、错误码提示或状态文案；统一复用领域接口函数和界面模型。
- 在副作用主体中同步调用状态更新来推导或重置界面状态；当前 ESLint 强制执行 `react-hooks/set-state-in-effect`。
- 忽略请求竞态、组件卸载和定时器清理，导致旧请求覆盖新选择或卸载后继续更新。
- 对链接、按钮和表单只做视觉交互而不提供键盘操作、可访问名称或提交中的禁用反馈。

## 必须遵循的约定

### React 副作用中的状态更新

不要只为了从组件属性或其他状态推导、重置本地界面状态，就在副作用主体中同步调用状态更新函数。应把重置逻辑放在触发状态转换的用户事件或异步加载器中；副作用只在异步回调或订阅回调中更新状态。

错误写法：

~~~tsx
useEffect(() => {
  setLoading(true)
  setError(null)
  void loadData(id).then(setData)
}, [id])
~~~

正确写法：

~~~tsx
function handleSelect(id: string) {
  setData(null)
  setError(null)
  void selectItem(id)
}

useEffect(() => {
  let canceled = false
  void loadData(id)
    .then((data) => {
      if (!canceled) setData(data)
    })
    .catch((error) => {
      if (!canceled) setError(error.message)
    })
  return () => {
    canceled = true
  }
}, [id])
~~~

### 异步界面

- 请求失败统一转换为中文可执行提示；冲突、校验错误、权限错误使用 `toErrorView` 等现有映射。
- 加载期间提供明确的状态展示，提交和危险操作防止重复触发；成功或失败应有用户可见反馈。
- 后台任务轮询使用 `usePolling`；快速搜索、切换详情时用请求序号或 `useLatestRequest` 使旧响应失效。

## 验证要求

- 前端代码改动执行 `npm run lint`、`npm run typecheck`、`npm run test` 和 `npm run build`（Node 需 ≥24）；构建包含客户端构建产物检查。
- 本地浏览器手工试用遵循根 `AGENTS.md` 的服务操作约定；开发工作树默认不启动服务。
- 不用未经验证的宽泛 lint 忽略、TypeScript 配置放宽或构建跳过来消除错误。

## 代码审查清单

- 交互状态是否有清晰的加载、空结果、错误、成功和禁用反馈？
- 异步请求是否清理、去重/失效旧结果，轮询是否会在终态停止？
- 接口数据结构、界面模型和组件属性类型是否各自处于合适位置？
- 表单、对话框、图标按钮和状态消息是否具备语义与无障碍属性？
- 是否复用现有 API 函数、通用组件、错误映射和样式方案？
