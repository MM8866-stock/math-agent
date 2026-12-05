# 前端目录结构

> 本文记录 Next.js 前端的实际代码组织方式。

## 概览

前端使用 Next.js App Router。路由页位于 `src/app`，业务界面和交互按领域放入 `src/features`，跨领域的通用界面放入 `src/components`。API 客户端、身份信息、通用钩子和展示适配器放入 `src/lib`。当前图标资源使用 `src/app/favicon.ico`；仓库没有单独的 `public/` 静态资源目录。

## 目录布局

~~~text
frontend/src/
├── app/                     # Next.js 路由页面、根布局与全局样式
├── components/              # 跨功能共享的界面组件
├── features/
│   ├── difficulty-reference/# 难度参考批次与盲审标注
│   ├── imports/             # 导入中心、区域裁剪审核与识别对比
│   ├── paper-composer/      # 条件式智能组卷与成卷快照查看
│   ├── papers/              # 试卷列表和详情
│   ├── questions/           # 题库、题目详情、初加工与元数据分析
│   ├── reviews/             # 审核队列与按卷/逐题审核工作台
│   └── settings/            # 审核策略、模型服务与用量统计设置
└── lib/
    ├── api/                 # 分域 API 客户端、同源基址（runtime.ts）与 DTO
    ├── auth/                # 浏览器认证状态（AuthProvider）与角色类型
    ├── hooks/               # 跨功能复用的 React 钩子
    └── view-models/         # 接口数据到界面状态的转换
~~~

## 模块组织

- `src/app` 的路由页负责把路由映射到功能组件，例如 `app/imports/page.tsx` 渲染 `features/imports/ImportCenter`。复杂交互与页面布局放在对应功能目录。
- 可被多个功能复用的基础组件放入 `src/components`；仅被一个功能使用的组件留在 `src/features/<功能>`。
- 某个功能的专用钩子、展示转换和样式与功能组件一起放在该功能目录；确认跨功能复用后再迁入 `src/lib`。
- `src/lib/api` 按接口领域拆分客户端函数；共享接口类型集中在 `api/types.ts`，通过 `api/index.ts` 导出。
- 全局样式入口为 `src/app/globals.css`。复杂且范围明确的功能样式可以单独放在对应功能目录，例如 `features/settings/provider-setup.css`。
- 当前站点图标采用 Next.js 的 `src/app/favicon.ico` 文件约定。新增需要使用根路径公开访问的静态文件时，先确认确有此需求，再使用 Next.js 的 `public/` 目录。

## 命名约定

- 路由段与目录采用 Next.js 约定；动态路由段使用方括号，如 `papers/[paperId]`。
- React 组件文件采用描述组件的 PascalCase 名称，如 `QuestionLibrary.tsx`；组件以具名导出为主。
- 钩子使用 `useXxx` 命名，接口和数据类型使用 `PascalCase`，工具函数和变量使用 `camelCase`。
- API 模块采用领域名小写文件名，如 `imports.ts`、`questions.ts`；样式文件使用描述功能的名称。

## 示例

- 导入入口与功能主体：`src/app/imports/page.tsx`、`src/features/imports/ImportCenter.tsx`。
- 题目接口和视图转换：`src/lib/api/questions.ts`、`src/lib/view-models/questions.ts`。
- 通用页面部件：`src/components/Pagination.tsx`。
