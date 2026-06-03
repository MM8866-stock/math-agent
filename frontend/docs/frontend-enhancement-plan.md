# 前端增强技术方案 v2

> 对齐原版《题库 MVP 架构方案》《题库 MVP 实现细节》，用于指导前端在不破坏现有后端契约的前提下，分阶段完善「资料导入 → 解析进度 → 草稿审核 → 正式入库 → 题库浏览」闭环。

---

## 1. 目标与边界

### 1.1 核心目标

第一阶段前端目标是跑通并增强题库 MVP 的完整人工闭环：

1. **资料导入**：支持 PDF、DOCX、PNG、JPG、JPEG、WebP；支持文件夹和多级嵌套文件夹递归导入。
2. **解析进度**：上传后轮询解析任务，展示阶段、进度、错误、草稿数量和低置信题数量。
3. **草稿审核**：低置信题优先，支持人工编辑、LLM 校正、拆题、合题、删除、单题/批量确认入库。
4. **来源校验**：审核页展示页面图、bbox 高亮、题图和公式来源，帮助人工审核兜底。
5. **正式题库浏览**：支持关键词检索、筛选、分页、卡片/表格视图、按需详情加载和完整元数据展示。
6. **质量保障**：关键工具函数、API client、上传/审核/题库流程必须有单元测试或集成测试覆盖。

### 1.2 明确不做或后置

- 不实现自动组卷、个性化讲义、学生画像、知识图谱等超出 MVP 的能力。
- 不在前端绕过后端校验；前端校验只用于交互体验，最终以服务端校验为准。
- 不把上传工作台的“标记完成”混同为正式入库审批；正式入库必须通过草稿发布接口完成。

---

## 2. 与原版 MVP 架构的对齐关系

| 原版阶段 | 前端职责 | 主要页面/模块 |
| --- | --- | --- |
| 文件上传 | 选择文件/文件夹、校验类型和大小、提交上传元数据 | `src/app/page.tsx`、`src/lib/import-workspace.ts` |
| 自动解析 | 轮询任务、展示阶段进度、错误和重试入口 | `src/app/page.tsx`、`src/lib/api.ts` |
| 自动初切 | 展示文件生成的草稿数量和低置信题数量 | 上传页、审核页 |
| 草稿审核 | 编辑字段、低置信排序、LLM 校正、拆题/合题、bbox 校验 | `src/app/review/page.tsx` |
| 正式入库 | 单题发布、批量发布、失败明细展示 | 审核页、API client |
| 检索展示 | 搜索、筛选、分页、题目详情、来源信息 | `src/app/questions/page.tsx` |

---

## 3. 前端架构与目录结构

```text
frontend/src/
  app/
    page.tsx              # 上传/导入工作台
    review/page.tsx       # 草稿审核工作台
    questions/page.tsx    # 正式题库浏览器
  components/
    DraftCard.tsx         # 草稿列表项
    FileUploader.tsx      # 基础上传组件
    LatexRenderer.tsx     # LaTeX 安全渲染
  lib/
    api.ts                # API client、类型定义、请求约定
    import-workspace.ts   # 递归导入、文件过滤、路径与树结构工具
```

### 3.1 模块拆分原则

- 页面组件只负责状态编排和展示，不承载复杂纯逻辑。
- 文件递归、树构建、大小格式化、文件类型判断等纯逻辑放入 `import-workspace.ts`。
- 所有后端调用统一经过 `api.ts`，避免页面直接写 axios/fetch。
- 可复用 UI 组件沉淀到 `components/`，避免在页面内复制长 JSX。

---

## 4. API 客户端与统一调用约定

### 4.1 Base URL

- 默认 Base URL 为 `/api/v1` 对应的服务地址。
- 本地开发可通过 `NEXT_PUBLIC_API_BASE_URL` 覆盖，例如 `http://localhost:8000/api/v1`。

### 4.2 请求头约定

API client 应统一处理：

- `Authorization: Bearer <token>`：除健康检查外，业务接口均应支持认证头。
- `X-Request-Id`：每个请求自动生成或透传，用于日志追踪。
- `Idempotency-Key`：上传、发布、批量发布、重试等关键 POST 操作支持传入幂等 key。

### 4.3 错误结构

前端统一把后端错误映射为：

```ts
type ApiErrorPayload = {
  code?: string
  message?: string
  request_id?: string
}
```

页面展示时必须优先展示 `message`，调试面板或日志可展示 `code` 和 `request_id`。

### 4.4 版本与并发控制

- 草稿 `PATCH /question-drafts/{draft_id}` 必须携带 `version`。
- 正式题 `PATCH /questions/{question_id}` 必须携带 `version`。
- 遇到 `409 VERSION_CONFLICT` 时，前端应提示用户刷新最新版本，不应静默覆盖。

### 4.5 分页与筛选

- 列表接口统一使用 `page` 和 `page_size`。
- 默认 `page_size=20`，最大 `page_size=100`。
- 搜索和筛选参数为空时不发送，避免后端误判空字符串。

---

## 5. 递归导入工作台方案

### 5.1 支持文件类型与限制

- 支持：PDF、DOCX、PNG、JPG、JPEG、WebP。
- 单文件上限：100MB。
- 页数上限由后端校验，前端只展示后端返回错误。

### 5.2 文件夹选择

通过隐藏 `input[type=file]` 搭配 `webkitdirectory` / `directory` 支持整目录选择。浏览器会在 `File.webkitRelativePath` 中保留相对路径，前端据此还原层级。

### 5.3 拖拽文件夹

拖拽场景使用 `DataTransferItem.webkitGetAsEntry()`：

1. 文件入口调用 `file()` 读取文件。
2. 目录入口调用 `createReader().readEntries()` 读取子项。
3. 对子目录递归处理。
4. 将递归路径写回 `webkitRelativePath`。
5. 过滤不支持格式和超大文件。

### 5.4 去重策略

导入队列按以下键去重：

```text
relative_path + file.size
```

后续如需更强一致性，可增加文件 hash，但不作为 MVP 首批要求。

### 5.5 目录树预览

导入文件转换为树结构：

```ts
type ImportTreeNode = {
  name: string
  path: string
  type: 'folder' | 'file'
  children: ImportTreeNode[]
  entry?: UploadEntry
}
```

交互要求：

- 文件夹节点支持折叠/展开。
- 文件节点展示相对路径、文件大小、状态、进度、错误信息。
- 支持全部展开、清空队列。

---

## 6. 上传任务轮询、失败处理与重试

### 6.1 上传元数据

上传表单应支持原版接口字段：

- `subject`
- `stage`
- `grade`
- `source_name`
- `source_year`
- `source_region`
- `license_type`

文件夹相对路径如需传给后端，应与后端明确字段名后再接入，不能擅自混用 `source_path`。

### 6.2 轮询策略

- 上传成功后通过 `GET /tasks/{task_id}` 轮询。
- 展示 `stage`、`progress`、`status`、`error`。
- `succeeded` 后再调用 `GET /files/{file_id}` 获取草稿数和低置信题数。
- `failed` / `canceled` 进入错误状态。
- 连续请求失败达到阈值后停止轮询并提示。
- 轮询总时长超过 SLA 缓冲值后停止，提示用户稍后刷新或重试。

### 6.3 重试策略

失败文件支持调用：

```http
POST /api/v1/files/{file_id}/retry
```

请求体：

```json
{
  "retry_from": "parsing",
  "page_range": [23, 24, 25]
}
```

前端要求：

- 只在 `failed` / `partially_failed` 时展示重试按钮。
- 支持选择重试阶段。
- 后端返回新 `task_id` 后重新进入轮询。
- 对单页失败，允许用户选择失败页范围重试。

### 6.4 “标记完成”与“确认入库”的语义边界

- **标记完成**：上传工作台前端状态，仅表示文件解析完成、可以进入审核，不写入正式题库。
- **确认入库**：审核页对草稿调用 `publish` 或 `batch-publish`，会写入 `questions`。

任何“审批”字样都应优先用于正式入库流程，上传页按钮建议使用“标记完成”。

---

## 7. 草稿审核页增强方案

审核页是人工兜底的核心页面，必须支持：

1. 低置信题优先排序。
2. 展示题干、选项、答案、解析、置信度、绑定状态、LLM 状态。
3. 编辑草稿字段并携带 `version` 保存。
4. 版本冲突时提示刷新，不覆盖别人修改。
5. 手动触发 LLM 校正：`POST /question-drafts/{draft_id}/llm-correct`。
6. 拆题：`POST /question-drafts/{draft_id}/split`。
7. 合题：`POST /question-drafts/{draft_id}/merge`。
8. 单题确认入库：`POST /question-drafts/{draft_id}/publish`。
9. 多选批量确认入库：`POST /question-drafts/batch-publish`。
10. 删除或驳回草稿。
11. 展示发布成功/失败明细，不只弹成功提示。

### 7.1 批量发布结果展示

批量发布返回成功和失败列表时，前端必须展示：

- 总数量。
- 成功数量。
- 失败数量。
- 每个失败草稿的 `error_code` 和 `message`。

---

## 8. 页面图与 bbox 联动方案

审核页应接入页面图作为核心能力，而非后续可选项。

### 8.1 页面数据来源

调用：

```http
GET /api/v1/files/{file_id}/pages?page_no=1
```

返回页面图、Markdown、JSON URL。

### 8.2 联动逻辑

点击草稿时：

1. 读取 `selectedDraft.source_pages`。
2. 定位首个 `page_no`。
3. 加载对应 `page_image_url`。
4. 根据 `source_pages[].bbox` 或 `source_bbox` 绘制高亮框。
5. 页面图可缩放时，bbox 按图片实际缩放比例换算。

### 8.3 空数据处理

- 没有 `source_pages` 时展示“暂无来源页信息”。
- 页面图加载失败时展示原始 Markdown / JSON 链接。
- bbox 缺失时仍展示页面图，但不画框。

---

## 9. 题库浏览方案

### 9.1 列表检索

调用：

```http
GET /api/v1/questions/search
```

基础筛选：

- `q`
- `subject`
- `stage`
- `grade`
- `question_type`
- `has_answer`
- `source_year`
- `source_region`
- `license_type`
- `page`
- `page_size`

高级筛选后续支持：

- `created_after`
- `created_before`

### 9.2 详情展示

调用：

```http
GET /api/v1/questions/{question_id}
```

详情面板展示：

- 题干、选项、答案、解析。
- 来源文件、来源草稿、来源页码、bbox。
- 图片、公式。
- 质量状态、许可协议、版本、创建/更新时间。

### 9.3 交互能力

- 卡片视图。
- 表格视图。
- 结果统计。
- 题型/学科分布。
- 详情侧栏。
- 展开/收起扩展信息。

---

## 10. 题库浏览性能策略

为避免 N+1 请求和首屏过慢：

- 列表默认只调用 `GET /questions/search`。
- 默认 `page_size=20`。
- 只有选中题目或展开题目时才调用 `GET /questions/{question_id}`。
- 已加载详情以 `question_id` 缓存在前端状态中。
- 切换页码或筛选条件时清理不相关缓存。
- 后续如确需批量完整展示，应新增后端批量详情接口，避免前端并发请求 100 个详情接口。

---

## 11. 前端安全渲染策略

题干、答案、解析、OCR 文本、LLM 建议都属于不可信内容。

要求：

- 默认按纯文本或受控 LaTeX 渲染。
- 禁止直接对题干、答案、解析使用 `dangerouslySetInnerHTML`。
- 搜索关键词高亮使用 React 节点拆分渲染 `<mark>`，不要拼 HTML 字符串。
- 如必须使用后端返回的 `stem_highlight` HTML，必须先进行白名单 sanitize，只允许安全标签。
- LaTeX 渲染组件必须禁用 HTML 注入能力。
- JSON 元数据使用 `<pre>` 展示时，必须通过 `JSON.stringify` 输出，不拼接 HTML。

---

## 12. 测试与验收标准

### 12.1 单元测试

必须覆盖：

- `import-workspace`：文件类型/大小过滤、相对路径恢复、目录递归、树构建、文件大小格式化。
- `api`：上传、任务、文件详情、文件页、重试、草稿列表/详情/编辑、LLM 校正、拆分、合并、发布、批量发布、题库搜索/详情。

### 12.2 集成测试

必须覆盖：

- 上传工作台：递归导入、折叠树、批量上传、失败提示。
- 审核页：低置信排序、编辑保存、LLM 校正、拆分/合并、发布失败明细。
- 题库页：搜索、筛选、按需加载详情、视图切换、安全高亮。

### 12.3 构建检查

每个前端 PR 至少运行：

```bash
npm run lint
npm test
npm run build
```

如涉及可视 UI 改动，能运行浏览器环境时应补充截图或 E2E。

---

## 13. 分阶段交付计划

### 阶段 1：API 客户端与契约对齐

- 统一 auth、request id、idempotency。
- 补齐上传 metadata。
- 补齐文件页、重试、LLM 校正、拆分、合并接口。
- 补齐 API 单元测试。

### 阶段 2：上传工作台修复

- 递归导入。
- 折叠树预览。
- 批量上传。
- 轮询超时/错误处理。
- “标记完成”和“确认入库”语义分离。

### 阶段 3：题库浏览安全与性能

- 移除 unsafe HTML。
- 按需加载详情。
- 高级筛选。
- 详情缓存。

### 阶段 4：审核页增强

- 页面图 + bbox 高亮。
- LLM 校正。
- 拆分/合并。
- 批量发布失败明细。

### 阶段 5：测试与 E2E

- 补齐上传/审核/题库集成测试。
- 修正或删除未接入的 E2E global setup。
- 需要真实浏览器时补充 Playwright 截图或 E2E。

---

## 14. 后续扩展方向

- 目录导入失败项重试队列和失败原因分组。
- 题库页保存筛选器。
- 题库导出 CSV。
- 批量标签与批量质量复核。
- 虚拟列表优化万级题库浏览。
- 正式题详情编辑抽屉并写入 lineage。
- 后端批量详情接口，降低题库详情 N+1 请求。

## 14. 2026-06 功能复核与方案修订

本轮复核针对“返回后上传记录丢失、题库检索过简、切题多切/少切”三个问题，形成以下修订要求：

### 14.1 上传工作台恢复能力

- 已上传并拿到 `file_id` 的记录必须写入本机 `localStorage`，保存字段包括 `file_id`、文件名、相对路径、大小、任务状态、草稿数、低置信题数和更新时间。
- 浏览器不能恢复原始 `File` 对象，因此恢复记录只允许“进入审核/查看状态”，不得展示“重新上传”动作；如需重传，必须提示用户重新选择原文件。
- 上传页禁止使用“审批”描述解析完成动作，统一使用“标记初审/标记完成”；正式入库仍只能发生在审核页的 publish/batch-publish 流程。
- 批量上传必须过滤恢复记录，仅对仍持有 `File` 对象且处于 `idle/error` 的记录发起上传。

### 14.2 题库浏览筛选与即时查询

- 基础筛选扩展为：`q`、`subject`、`stage`、`grade`、`question_type`、`has_answer`、`source_year`、`source_region`、`license_type`、`page`、`page_size`。
- 前端快捷筛选（例如“只看缺答案”）不得依赖 React state 异步更新后的旧值，必须把本次覆盖值直接传入查询函数。
- 重置筛选必须同时重置查询参数和分页大小，并使用重置后的表单快照发起请求。
- 当前 MVP 可以在列表页补齐本页详情用于展示完整元数据；当真实数据量增加后，应切换到“选中/展开时按需加载详情”的性能策略。

### 14.3 可视化验收

- 只要修改上传页、审核页或题库页布局，具备浏览器二进制的环境必须补充截图。
- 若环境缺少 Playwright 浏览器，应在交付说明中记录限制，并在 CI 或本地执行 `npx playwright install` 后补跑截图/E2E。
