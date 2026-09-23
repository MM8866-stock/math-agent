# 类型安全

> 本文记录前端 TypeScript 的配置事实和类型边界。

## 概览

前端使用 TypeScript，`frontend/tsconfig.json` 开启 `strict: true` 和 `noEmit: true`。Next.js ESLint 另启用 TypeScript 规则。后端 Pydantic schema 是 API 输入输出的运行时校验边界；前端 DTO 目前手工维护，没有引入 Zod 等运行时 schema 库。

## 类型组织

- API 请求参数和响应 DTO 集中在 `src/lib/api/types.ts`，按领域拆分的 API 函数位于同目录的 `imports.ts`、`papers.ts`、`questions.ts`、`candidates.ts`、`settings.ts`。
- 组件专用的属性类型放在组件旁边；跨功能共享类型才放入 `src/lib`。
- 业务展示类型放在 `src/lib/view-models`；不要将接口数据结构和界面标签/样式字段混成一个类型。
- API 函数用 Axios 泛型标注预期响应形状。该标注只在编译期提供约束，不代表浏览器已验证服务器实际返回内容。

## 校验与不可信数据

- 由用户输入、URL、浏览器存储或外部响应得到的数据，在做类型判断之前视为不可信；API 结构校验由后端 Pydantic 承担。
- 解析错误响应时使用 `unknown` 并做对象、数组和字段检查；参见 `src/lib/view-models/errors.ts`。
- 没有运行时校验器时，不要把 `as SomeDto` 当作校验手段。若新增真正需要前端运行时 schema 校验的边界，应先确认需求并统一方案，不要局部复制一套验证逻辑。

## 常用模式

- 优先使用字面量联合类型表达有限状态，例如 `'queued' | 'running' | 'succeeded'`。
- 使用类型别名表达简单联合/组合，使用接口描述可扩展的对象结构；用 `import type` 引入纯类型。
- 对动态键使用 `Record<Key, Value>`，但键和值都应尽可能具体。开放 JSON 字段使用 `unknown`，解析后再收窄。
- 对可空字段明确标注 `null`；不要在没有检查的情况下使用非空断言。

## 禁止模式

- 不使用 `any` 绕过类型检查；边界确实无法预知的数据使用 `unknown` 并增加类型守卫。
- 不用双重类型断言、非空断言或宽泛断言掩盖可能的空值和运行时错误。
- 不为消除编译错误而把真实联合状态扩大成任意字符串；确有兼容后端未来值的字段，应明确标注并在界面模型中提供未知状态兜底。
- 不复制后端枚举和校验规则到多个前端文件；稳定 API 契约集中维护，展示映射集中处理。
