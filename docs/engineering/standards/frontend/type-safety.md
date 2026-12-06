# 类型安全

> 编译期 `strict: true` 由 `frontend/tsconfig.json` 与 `npm run typecheck` 强制；`no-explicit-any`、`@typescript-eslint/no-non-null-assertion` 与 `@typescript-eslint/consistent-type-imports` 由 `frontend/eslint.config.mjs` 强制。本文仅保留静态检查无法替代的运行时边界约定。

## 类型分层与事实源

- API 请求/响应 DTO 集中在 `frontend/src/lib/api/types.ts`（按领域拆分的请求函数位于 `frontend/src/lib/api/`）；展示专用类型放 `frontend/src/lib/view-models/`，组件 props 就近定义，不把后端 DTO 与界面样式/文案字段混成同一类型。
- 不在多个前端文件复制后端枚举与错误码；展示映射集中维护，前端 `errors.ts` 引用的错误码合法性由 `backend/tests/test_engineering_contracts.py` 跨端校验。

## 不可信数据与运行时边界

- 前端**未引入 Zod 等运行时 schema 校验库**，Axios 泛型标注只在编译期生效，不验证服务端实际返回结构。
- 用户输入、URL、浏览器存储、开放 JSON 字段与外部错误响应一律先按 `unknown` 处理并做显式类型守卫收窄（参见 `frontend/src/lib/view-models/errors.ts`）；**禁止用 `as SomeDto` 或双重类型断言冒充运行时校验**。
- 有限状态优先使用字面量联合类型；确需兼容后端未来扩展值时，在 `view-models` 中提供明确的未知状态兜底，不为消编译错而把联合类型退化为裸 `string`。
