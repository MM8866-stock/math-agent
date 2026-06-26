---
generated_by: Codex
generated_at: 2026-06-26T00:00:00+08:00
task_type: architecture
related_plan: ../planning/code-structure-optimization-plan-2026-06-26.md
tags:
  - 代码结构
  - 模块边界
  - 重构
---

# 代码结构重构后模块边界

本文记录阶段 0 到阶段 7 完成后的主要模块边界。它用于后续新增功能时判断代码应该放在哪里，避免业务逻辑重新堆回入口文件。

## 后端边界

### 导入任务

`backend/app/tasks/parse_tasks.py` 只保留 Celery task 装饰器、任务名兼容和入口调度。真实导入逻辑拆到 `backend/app/tasks/import_pipeline/`：

- `stage_state.py`：阶段 JSON、总任务进度和状态写入。
- `task_state.py`：任务运行、失败、取消检查。
- `mineru_stage.py`：MinerU 解析、DOCX fallback 和页面产物落库。
- `split_stage.py`：full.md 读取、草稿清理、切题和 block 绑定。
- `classify_stage.py`：草稿批量分类和并发控制。
- `dispatcher.py`：`retry_from` 解析和下一阶段投递。
- `compatibility.py`：历史 `parse_file_pipeline` 入口兼容。

### 分类服务

`backend/app/services/classification_service.py` 是兼容门面。分类领域逻辑在 `backend/app/services/classification/`：

- `taxonomy.py`：默认知识体系、topic 和 rubric 读取。
- `prompts.py`：单题和批量分类 prompt。
- `topic_matching.py`：候选知识点和标签匹配。
- `llm_gateway.py`：分类 LLM 请求、重试和错误信息。
- `response_parsing.py`：JSON 响应解析。
- `difficulty.py`：难度规则、校准和等级映射。
- `suggestions.py`：元数据建议确认、跳过和生命周期。
- `applicator.py`：单题/批量分类应用编排。

保留 `classification_service.py` 的原因：测试仍需要旧模块上的 `_call_llm`、`settings`、`json`、`httpx` 和重试常量做 monkeypatch；生产代码也还有少量旧入口引用。

### 文件和草稿 API

`backend/app/api/files.py`、`backend/app/api/drafts.py` 现在主要负责 HTTP 参数读取和响应返回。业务逻辑下沉到：

- `backend/app/services/files/`：上传保存、批次、文件查询、阶段控制、状态序列化。
- `backend/app/services/drafts/`：草稿查询、编辑、发布、元数据建议、手动分类。

### 切题流水线

`backend/app/pipeline/llm_splitter.py` 是兼容门面。真实切题逻辑拆到 `backend/app/pipeline/splitting/`：

- `types.py`：切题常量、调用指标、路由决策和页面分块类型。
- `prompts.py`：整篇、页级、路由和分块切题 prompt。
- `llm_gateway.py`：LLM 请求、重试、错误消息和调用指标。
- `response_parser.py`：响应字段容错、答案解析修复和路由解析。
- `routing.py`：页级路由、规则兜底和页面分块。
- `orchestrator.py`：整篇切题和分块切题编排入口。

保留 `llm_splitter.py` 的原因：测试仍直接 patch `_call_llm_split`、`LLM_RETRY_DELAYS_SECONDS`、`settings`、`httpx` 和 `json`；导入流水线也保留旧公开入口。

## 前端边界

### 导入阶段

真实实现位于 `frontend/src/features/import-stage/`：

- `ImportStagePage.tsx`：导入阶段页面状态和布局。
- `utils/stageStatus.ts`：阶段状态、按钮可用性、批次汇总和错误消息提取。

`frontend/src/components/ImportStagePage.tsx` 是兼容导出，避免旧 import 立即失效。

### 审核页

`frontend/src/app/review/page.tsx` 保留主审核状态和动作。独立模块：

- `_components/SourceTracePanel.tsx`：源文档定位侧栏。
- `_utils/sourceTrace.ts`：来源页、后端资源地址、OCR block 文本和 bbox 标签。

### 题库页

`frontend/src/app/questions/page.tsx` 保留搜索状态、请求和页面组合。独立模块：

- `_components/FieldBlock.tsx`：详情字段块。
- `_utils/labels.ts`：题型、学科、内容/元数据提示、难度证据和来源页格式化。
- `_utils/highlight.tsx`：搜索关键词高亮和公式保护。

### API 客户端

`frontend/src/lib/api.ts` 是 1 行兼容导出。真实 API 客户端在 `frontend/src/lib/api/`：

- `client.ts`：axios 实例、`API_BASE_URL` 和查询参数过滤。
- `types.ts`：跨领域共享类型。
- `files.ts`：文件、批次和导入控制 API。
- `tasks.ts`：任务状态 API。
- `topics.ts`：知识点目录 API。
- `drafts.ts`：草稿、元数据建议和发布 API。
- `questions.ts`：正式题库搜索和详情 API。
- `index.ts`：统一导出。

保留 `api.ts` 的原因：页面和测试仍统一从 `@/lib/api` 导入；阶段 7 不强制迁移全部 import，避免一次性扩大前端 diff。

## 后续约束

- 新增后端路由时，路由层只做参数读取、权限/错误映射和响应返回；业务规则放到 `services/` 或领域包。
- 新增导入流水线步骤时，优先放到 `import_pipeline/`，不要回填到 `parse_tasks.py`。
- 新增分类、切题规则时，优先扩展对应领域模块，兼容门面只做导出。
- 新增前端页面时，页面文件超过 600 行就应优先抽 `_components`、`_hooks` 或 `_utils`。
- 新增前端接口时，优先放入 `frontend/src/lib/api/` 的领域模块，再从 `index.ts` 导出。

