---
generated_by: Codex
generated_at: 2026-06-26T00:00:00+08:00
task_type: analysis
related_files:
  - docs/planning/code-structure-optimization-plan-2026-06-26.md
  - backend/app/tasks/parse_tasks.py
  - backend/app/services/classification_service.py
  - backend/app/api/files.py
  - backend/app/api/drafts.py
  - frontend/src/lib/api.ts
tags:
  - 代码结构
  - 阶段0
  - 基线验证
  - 边界清单
version: 1.0
status: done
---

# 代码结构优化阶段 0 基线与边界清单

- **日期**: 2026-06-26
- **对应计划**: `docs/planning/code-structure-optimization-plan-2026-06-26.md`
- **阶段目标**: 在拆分大文件前，确认当前可复现的质量门禁、公开入口、兼容任务名和高风险业务行为。
- **结论**: 前端基线健康；后端已补齐本地虚拟环境并完成阶段 0 目标门禁。基线过程中修复了一个业务异常响应序列化问题。

## 1. 当前工作区状态

| 检查项 | 结果 |
|---|---|
| `git status --short` | 干净 |
| 最近提交 | `952c2b8 新增代码结构阶段优化计划` |
| 本阶段业务代码变更 | 无 |

## 2. 基线命令结果

### 2.1 后端

| 命令 | 结果 | 说明 |
|---|---|---|
| `.\.venv\Scripts\python.exe -m ruff check app/` | 通过 | 后端应用代码静态检查通过 |
| `.\.venv\Scripts\python.exe -m pytest tests/test_pipeline_stages.py` | 通过 | 12 个导入流水线阶段用例通过 |
| `.\.venv\Scripts\python.exe -m pytest tests/test_classification.py` | 通过 | 22 个分类服务用例通过 |
| `.\.venv\Scripts\python.exe -m pytest tests/test_api_integration.py` | 通过 | 45 个 API 集成用例通过 |

后端环境事实：

- 当前 Python: `Python 3.12.10`
- 已在 `backend/.venv` 创建本地虚拟环境；该目录已被 `.gitignore` 忽略。
- 已安装 `backend/requirements.txt` 和 `ruff`。
- CI 工作流中 `ruff` 是在 lint 步骤单独安装，因此本次不修改 `requirements.txt`。

基线过程中发现并修复：

- `BusinessError` 被全局异常处理器转换为 JSON 响应时，如果请求链路没有写入 `request.state.request_id`，旧写法会把不可序列化的 `State` 对象放入响应体，导致本应返回 4xx 的业务异常变成 `TypeError: Object of type State is not JSON serializable`。
- 修复位置：`backend/app/utils/errors.py`。

### 2.2 前端

| 命令 | 结果 | 说明 |
|---|---|---|
| `npm run lint` | 通过 | ESLint 无报错 |
| `npm test` | 通过 | 9 个测试文件、75 个用例通过 |
| `npm run build` | 通过 | Next.js 生产构建成功 |
| `npx playwright test tests/e2e/import-stages.spec.ts` | 通过 | 12 个导入阶段 E2E 用例通过 |

前端环境事实：

- Node: `v24.14.0`
- npm: `11.9.0`
- `frontend/node_modules` 已存在。
- Playwright 配置默认启动或复用 `http://localhost:3000`，本次导入阶段 E2E 没有设置 `E2E_START_BACKEND=1`，因此没有启动后端。

## 3. 后端公开入口清单

### 3.1 文件 API

| 路由 | 代码位置 | 保护点 |
|---|---|---|
| `POST /files/upload` | `backend/app/api/files.py:758` | 上传保存、批次创建、dispatcher 投递、响应 `202` |
| `GET /files` | `backend/app/api/files.py:944` | 文件分页、筛选、latest task 组装 |
| `GET /files/batches` | `backend/app/api/files.py:996` | 导入批次汇总 |
| `GET /files/batches/{batch_id}` | `backend/app/api/files.py:1073` | 批次内文件分页 |
| `POST /files/bulk/retry` | `backend/app/api/files.py:1109` | 批量按阶段重试 |
| `POST /files/bulk/pause` | `backend/app/api/files.py:1146` | 批量暂停 |
| `POST /files/bulk/cancel` | `backend/app/api/files.py:1179` | 批量取消 |
| `POST /files/clear-all` | `backend/app/api/files.py:1212` | 清空文件和存储产物 |
| `GET /files/{file_id}` | `backend/app/api/files.py:1271` | 文件详情 |
| `PATCH /files/{file_id}` | `backend/app/api/files.py:1295` | 文件元数据更新 |
| `POST /files/{file_id}/archive` | `backend/app/api/files.py:1366` | 归档文件 |
| `GET /files/{file_id}/pages` | `backend/app/api/files.py:1393` | OCR 页面内容 |
| `POST /files/{file_id}/retry` | `backend/app/api/files.py:1434` | 单文件按阶段重试 |
| `POST /files/{file_id}/pause` | `backend/app/api/files.py:1472` | 单文件暂停 |
| `DELETE /files/{file_id}` | `backend/app/api/files.py:1495` | 删除文件和相关产物 |

### 3.2 草稿 API

| 路由 | 代码位置 | 保护点 |
|---|---|---|
| `GET /drafts` | `backend/app/api/drafts.py:355` | 草稿分页、状态筛选 |
| `GET /drafts/{draft_id}` | `backend/app/api/drafts.py:437` | 草稿详情 |
| `GET /drafts/{draft_id}/source` | `backend/app/api/drafts.py:503` | 源追踪、页面和 block 组装 |
| `PATCH /drafts/{draft_id}` | `backend/app/api/drafts.py:629` | 草稿内容、元数据和状态编辑 |
| `POST /drafts/{draft_id}/classify` | `backend/app/api/drafts.py:741` | 单题分类 |
| `GET /drafts/{draft_id}/metadata-suggestions` | `backend/app/api/drafts.py:801` | 元数据建议列表 |
| `GET /drafts/{draft_id}/ingestion-issues` | `backend/app/api/drafts.py:846` | 导入问题列表 |
| `POST /drafts/{draft_id}/metadata/confirm` | `backend/app/api/drafts.py:882` | 确认元数据 |
| `POST /drafts/{draft_id}/metadata/skip` | `backend/app/api/drafts.py:930` | 跳过元数据 |
| `POST /drafts/{draft_id}/metadata-suggestions/{suggestion_id}/accept` | `backend/app/api/drafts.py:974` | 接受单条建议 |
| `POST /drafts/{draft_id}/metadata-suggestions/{suggestion_id}/reject` | `backend/app/api/drafts.py:1046` | 拒绝单条建议 |
| `POST /drafts/{draft_id}/publish` | `backend/app/api/drafts.py:1099` | 单题发布和重复题检测 |
| `POST /drafts/batch-publish` | `backend/app/api/drafts.py:1166` | 批量发布 |
| `POST /drafts/batch-metadata/skip` | `backend/app/api/drafts.py:1258` | 批量跳过元数据 |
| `POST /drafts/batch-content/ready` | `backend/app/api/drafts.py:1304` | 批量标记内容就绪 |
| `DELETE /drafts/{draft_id}` | `backend/app/api/drafts.py:1348` | 删除草稿 |

### 3.3 题库和任务 API

| 路由 | 代码位置 | 保护点 |
|---|---|---|
| `GET /questions/search` | `backend/app/api/questions.py:33` | 题库搜索和筛选 |
| `GET /questions/{question_id}` | `backend/app/api/questions.py:211` | 正式题详情 |
| `PATCH /questions/{question_id}` | `backend/app/api/questions.py:273` | 正式题编辑 |
| `DELETE /questions/{question_id}` | `backend/app/api/questions.py:367` | 正式题删除 |
| `GET /tasks/{task_id}` | `backend/app/api/tasks.py:20` | 导入任务状态、三阶段 steps 组装 |

## 4. Celery 任务名兼容清单

阶段 1 拆 `parse_tasks.py` 时必须保持以下 task name 不变：

| 任务名 | 函数 | 代码位置 | 保护点 |
|---|---|---|---|
| `app.tasks.dispatch_import_pipeline` | `dispatch_import_pipeline` | `backend/app/tasks/parse_tasks.py:1443` | dispatcher 入口 |
| `app.tasks.parse_mineru_task` | `parse_mineru_task` | `backend/app/tasks/parse_tasks.py:1513` | MinerU 阶段 |
| `app.tasks.split_questions_task` | `split_questions_task` | `backend/app/tasks/parse_tasks.py:1602` | 切题阶段 |
| `app.tasks.classify_drafts_task` | `classify_drafts_task` | `backend/app/tasks/parse_tasks.py:1704` | 分类阶段 |
| `app.tasks.parse_file_pipeline` | `parse_file_pipeline` | `backend/app/tasks/parse_tasks.py:1783` | 旧入口兼容 |
| `app.tasks.llm_correct_draft` | `llm_correct_draft` | `backend/app/tasks/parse_tasks.py:1796` | LLM 纠错 |

## 5. 分类服务公开函数清单

阶段 2 拆 `classification_service.py` 时，以下函数应继续可从原模块导入，直到全仓库引用完成迁移：

| 函数 | 代码位置 | 保护点 |
|---|---|---|
| `ensure_default_taxonomy` | `backend/app/services/classification_service.py:57` | 默认知识体系初始化 |
| `load_topics` | `backend/app/services/classification_service.py:143` | 按学科读取知识点 |
| `load_active_rubric` | `backend/app/services/classification_service.py:163` | 读取启用评分规则 |
| `build_classification_prompt` | `backend/app/services/classification_service.py:275` | 单题 prompt 文案 |
| `select_candidate_topics` | `backend/app/services/classification_service.py:325` | 候选知识点选择 |
| `score_difficulty` | `backend/app/services/classification_service.py:1020` | 难度评分 |
| `accept_metadata_for_draft` | `backend/app/services/classification_service.py:1163` | 确认草稿元数据 |
| `skip_metadata_for_draft` | `backend/app/services/classification_service.py:1191` | 跳过草稿元数据 |
| `build_batch_classification_prompt` | `backend/app/services/classification_service.py:1216` | 批量分类 prompt 文案 |
| `apply_classification_batch` | `backend/app/services/classification_service.py:1521` | 批量分类落库 |
| `apply_classification_to_draft` | `backend/app/services/classification_service.py:1621` | 单题分类落库 |

## 6. 前端公开入口清单

### 6.1 路由入口

| 路由 | 文件 | 保护点 |
|---|---|---|
| `/` | `frontend/src/app/page.tsx` | 首页导入和审核入口 |
| `/files` | `frontend/src/app/files/page.tsx` | 文件库 |
| `/import/mineru` | `frontend/src/app/import/mineru/page.tsx` | MinerU 阶段工作台 |
| `/import/split` | `frontend/src/app/import/split/page.tsx` | 切题阶段工作台 |
| `/import/classify` | `frontend/src/app/import/classify/page.tsx` | 分类阶段工作台 |
| `/review` | `frontend/src/app/review/page.tsx` | 草稿审核 |
| `/questions` | `frontend/src/app/questions/page.tsx` | 题库 |

### 6.2 API 客户端导出

阶段 6 拆 `frontend/src/lib/api.ts` 时，以下导出需要保持兼容或完成全量迁移：

| 类型 | 导出 |
|---|---|
| 客户端 | `API_BASE_URL`、`api` |
| 基础类型 | `PaginatedResponse`、`UploadMetadata`、`UploadResponse` |
| 文件类型 | `FileInfo`、`FilePatchRequest`、`FileSearchParams`、`PageInfo`、`FilePagesResponse`、`FileRetryRequest`、`RetryResponse`、`ImportBatchSummary`、`FileBulkActionRequest`、`FileBulkActionResponse` |
| 任务类型 | `TaskStatus` |
| 分类/草稿类型 | `TopicItem`、`TopicListResponse`、`KnowledgePoint`、`DraftSummary`、`DraftDetail`、`DraftSourceBlock`、`DraftSourcePage`、`DraftSource`、`DraftPatchRequest`、`DraftPatchResponse`、`MetadataSuggestion`、`MetadataStatusResponse`、`BatchDraftStatusResponse`、`IngestionIssue` |
| 草稿操作类型 | `DraftSplitRequest`、`DraftSplitResponse`、`DraftMergeRequest`、`DraftMergeResponse`、`LlmCorrectResponse`、`DraftClassifyResponse`、`PublishRequest`、`PublishResponse`、`BatchPublishResponse` |
| 题库类型 | `QuestionSummary`、`QuestionDetail`、`QuestionSearchParams` |
| 文件 API | `uploadFile`、`getFileInfo`、`listFiles`、`listImportBatches`、`getImportBatchFiles`、`updateFile`、`getFilePages`、`retryFile`、`retryFilesBulk`、`pauseFilesBulk`、`cancelFilesBulk`、`cancelFile`、`clearAllFiles`、`pauseFileStage`、`archiveFile` |
| 任务 API | `getTaskStatus` |
| 草稿 API | `listTopics`、`listDrafts`、`getDraftDetail`、`getDraftSource`、`patchDraft`、`llmCorrectDraft`、`classifyDraft`、`listMetadataSuggestions`、`listIngestionIssues`、`confirmDraftMetadata`、`skipDraftMetadata`、`acceptMetadataSuggestion`、`rejectMetadataSuggestion`、`batchSkipMetadata`、`batchMarkContentReady`、`splitDraft`、`mergeDraft`、`publishDraft`、`batchPublishDrafts`、`deleteDraft` |
| 题库 API | `searchQuestions`、`getQuestionDetail` |

## 7. 高风险行为保护清单

后续每个拆分阶段至少要保护以下行为：

| 行为 | 涉及阶段 | 建议证据 |
|---|---|---|
| 上传文件后创建或复用导入批次，并投递 dispatcher | 阶段 1、3 | API 集成测试或 upload 相关测试 |
| `retry_from` 能从 MinerU、切题、分类正确恢复 | 阶段 1、3 | `tests/test_pipeline_stages.py` |
| 暂停和取消不会把文件推进到成功状态 | 阶段 1、3、5 | 后端 pipeline 测试 + 前端导入阶段 E2E |
| 三阶段 `steps` 进度和状态对前端稳定 | 阶段 1、3、5 | `GET /tasks/{task_id}` 测试 + E2E |
| 分类成功写入知识点、难度和元数据建议 | 阶段 1、2 | `tests/test_classification.py` |
| 分类失败保留错误信息且不误发布 | 阶段 1、2 | 分类失败用例 |
| 草稿发布前校验完整性和重复题 | 阶段 3、5 | API 集成测试 + review flow 单测 |
| 前端导入阶段批量运行、继续、暂停、取消 payload 不变 | 阶段 5、6 | `tests/e2e/import-stages.spec.ts` |
| 前端页面拆分后 `/review`、`/questions`、`/import/*` 路由仍能构建 | 阶段 5、6 | `npm run build` |

## 8. 进入阶段 1 前的处理建议

1. 后端拆分阶段统一使用 `backend/.venv/Scripts/python.exe` 运行门禁。
2. 阶段 1 每次拆分后至少运行：
   - `.\.venv\Scripts\python.exe -m ruff check app/`
   - `.\.venv\Scripts\python.exe -m pytest tests/test_pipeline_stages.py`
   - 涉及 API 响应时追加 `.\.venv\Scripts\python.exe -m pytest tests/test_api_integration.py`
3. 前端阶段拆分可直接依赖本次通过的 lint、vitest、build 和导入阶段 E2E 作为基线。

## 9. 变更记录

| 日期 | 变更内容 | 负责人 |
|---|---|---|
| 2026-06-26 | 创建阶段 0 基线与边界清单 | Codex |
| 2026-06-26 | 补齐后端虚拟环境，修复错误响应序列化问题，并更新后端基线结果 | Codex |
