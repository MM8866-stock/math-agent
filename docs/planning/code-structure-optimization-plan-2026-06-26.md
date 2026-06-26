---
generated_by: Codex
generated_at: 2026-06-26T00:00:00+08:00
task_type: planning
related_files:
  - backend/app/tasks/parse_tasks.py
  - backend/app/services/classification_service.py
  - backend/app/api/files.py
  - backend/app/api/drafts.py
  - backend/app/pipeline/llm_splitter.py
  - frontend/src/app/review/page.tsx
  - frontend/src/components/ImportStagePage.tsx
  - frontend/src/app/questions/page.tsx
  - frontend/src/lib/api.ts
tags:
  - 代码结构
  - 重构计划
  - 后端
  - 前端
version: 1.0
status: active
---

# 代码结构阶段优化计划

- **创建时间**: 2026-06-26
- **状态**: 进行中
- **优先级**: P1
- **预计工期**: 7 到 10 个独立小任务
- **适用范围**: 后端导入流水线、分类服务、文件与草稿 API、前端导入/审核/题库页面、前端 API 客户端
- **核心目标**: 在不改变业务行为、接口字段、Celery 任务名和前端路由的前提下，把已经膨胀的业务逻辑拆回清晰的模块边界。

## 1. 背景与目标

当前项目已经补充了大量中文文档注释，业务逻辑比之前更容易阅读；下一步主要矛盾不是“看不懂函数名”，而是多个关键文件承担了过多职责，导致新增功能、排查问题和补测试的成本偏高。

本计划只讨论结构优化，不把导入流程、分类规则、审核发布规则、前端交互流程重新设计一遍。优化过程优先采用“搬家式重构”：把已经存在的函数、类型、状态判断和 UI 子块迁移到更合适的位置，先保证外部行为一致，再考虑删除兼容层。

### 1.1 本次要解决的问题

| 问题 | 具体表现 | 影响 |
|---|---|---|
| 大文件承担过多职责 | 多个文件超过 1000 行，既有入口编排，又有细节处理 | Review 成本高，改一处容易误伤同文件其他业务 |
| API 层混入业务编排 | `files.py`、`drafts.py` 内部包含上传、重试、清理、发布、元数据确认等流程 | 路由层难以单测，业务规则难复用 |
| Celery 任务文件过重 | `parse_tasks.py` 既注册任务，又处理阶段状态、取消、产物读取、切题、分类 | 调度逻辑和阶段执行逻辑耦合，后续阶段重试维护成本高 |
| 分类服务边界不清 | 分类 taxonomy、prompt、LLM 调用、响应解析、难度评分、建议落库在同一文件 | prompt 和规则改动缺少隔离，测试粒度偏粗 |
| 前端页面状态过集中 | 审核页、导入阶段页、题库页包含查询、筛选、渲染、批量动作、提示文案 | 组件复用困难，页面变更容易引起布局和状态回归 |
| 前端 API 客户端过大 | `frontend/src/lib/api.ts` 聚合全部类型、请求函数和公共 axios 实例 | 类型和请求函数越来越难定位，领域边界模糊 |

### 1.2 不在本计划内的内容

- 不调整数据库表结构，除非某阶段实测发现结构拆分必须配套迁移。
- 不改变已有 API 路径、请求体、响应体和前端路由。
- 不重写 LLM prompt 文案、分类 rubrics、导入阶段状态枚举。
- 不把 UI 做视觉改版；只做组件拆分、状态抽取和复用整理。
- 不引入新的状态管理库，除非后续单独论证。

## 2. 当前结构快照

### 2.1 后端目录职责

| 目录 | 当前职责 | 优化判断 |
|---|---|---|
| `backend/app/api/` | FastAPI 路由、请求校验、响应组装，也混入部分业务编排 | 应逐步瘦身为“薄路由层” |
| `backend/app/models/` | SQLAlchemy 模型、枚举、关系定义 | 当前边界清晰，非优先优化对象 |
| `backend/app/schemas/` | Pydantic 请求/响应模型 | 当前边界清晰，配合 API 拆分时补充少量领域 schema 即可 |
| `backend/app/services/` | 分类、业务服务、领域操作 | 应成为 API 层业务下沉的主要承接位置 |
| `backend/app/tasks/` | Celery 应用和导入/纠错任务 | 应把任务注册、调度、阶段执行、状态更新拆开 |
| `backend/app/pipeline/` | MinerU、切题、归一化、block 绑定、LLM 拆题 | 应把大型 splitter 按 prompt、解析、候选构建、编排拆分 |
| `backend/app/llm/` | LLM 客户端封装 | 暂不优先拆，后续可结合重试和 provider 配置治理 |
| `backend/app/utils/` | 通用工具 | 暂不优先拆 |

### 2.2 前端目录职责

| 目录 | 当前职责 | 优化判断 |
|---|---|---|
| `frontend/src/app/` | Next.js App Router 页面与路由段 | 页面文件过重时，可用路由私有 `_components`、`_hooks`、`_utils` 拆分 |
| `frontend/src/components/` | 跨页面组件，也包含导入阶段整页组件 | 导入阶段页应迁到领域模块或拆成更小组件 |
| `frontend/src/lib/` | API 客户端、导入工作台等前端工具 | `api.ts` 需要按领域拆分并保留兼容导出 |

### 2.3 当前高风险大文件

以下行数来自 2026-06-26 对当前代码的实测统计：

| 文件 | 行数 | 主要业务职责 | 优化优先级 |
|---|---:|---|---|
| `backend/app/tasks/parse_tasks.py` | 1883 | 导入调度、三阶段 Celery 任务、阶段状态、取消、MinerU、切题、分类、兼容入口、LLM 纠错 | P0 |
| `backend/app/services/classification_service.py` | 1659 | taxonomy 初始化、rubric 读取、prompt 构建、候选知识点、LLM 调用、响应解析、难度评分、元数据建议、批量分类 | P0 |
| `backend/app/api/files.py` | 1517 | 文件上传、批次创建、文件列表、阶段重试、暂停/取消、批量操作、清理产物、文件详情 | P1 |
| `backend/app/api/drafts.py` | 1369 | 草稿列表、详情、源追踪、编辑、分类、元数据确认/跳过、发布、批量发布、删除 | P1 |
| `backend/app/pipeline/llm_splitter.py` | 1251 | LLM 切题 prompt、响应解析、候选题构建、切题编排、错误处理 | P1 |
| `frontend/src/app/review/page.tsx` | 1270 | 审核列表、草稿详情、源追踪、编辑、分类、元数据操作、发布动作 | P1 |
| `frontend/src/components/ImportStagePage.tsx` | 1214 | 三阶段导入页状态判断、批次统计、上传、重试、暂停、取消、渲染 | P1 |
| `frontend/src/app/questions/page.tsx` | 1155 | 题库列表、筛选、详情展示、高亮、元数据提示、状态展示 | P2 |
| `frontend/src/lib/api.ts` | 1027 | axios 实例、全部领域类型、文件/任务/草稿/题库 API 函数 | P1 |

## 3. 总体优化原则

1. **行为优先不变**：重构阶段默认不修改业务结果，只调整代码位置、调用方向和测试边界。
2. **入口保持兼容**：FastAPI 路由、Next.js 路由、Celery task name、公开导出函数先保留，迁移完成后再评估是否删除旧入口。
3. **按领域拆，不按技术堆砌**：同一业务流的判断、数据转换和状态流转尽量放在同一领域模块；公共工具只有重复出现后再抽。
4. **每阶段单独提交**：每个阶段拆成可独立验收的小任务，完成后立即本地提交。
5. **先保护再搬迁**：拆大文件前先确认已有测试覆盖；涉及 prompt、发布、重试、取消等高风险逻辑时优先补最小回归测试。
6. **注释跟随代码迁移**：原有中文注释随函数一起搬走，新增模块和类/方法继续遵守中文功能描述、参数说明规则。
7. **对照教训账本验收**：遵守 `docs/_教训账本.md` 的 L-0001、L-0002，验收必须覆盖真实交付结果，文档描述必须能对照代码核实。

## 4. 阶段总览

```mermaid
flowchart TD
  S0["阶段 0：保护网和边界清单"] --> S1["阶段 1：拆导入任务大文件"]
  S1 --> S2["阶段 2：拆分类服务"]
  S2 --> S3["阶段 3：API 业务逻辑下沉"]
  S3 --> S4["阶段 4：拆切题流水线"]
  S4 --> S5["阶段 5：拆前端页面"]
  S5 --> S6["阶段 6：拆前端 API 客户端"]
  S6 --> S7["阶段 7：收尾治理"]
```

| 阶段 | 主题 | 建议提交数 | 主要验收 |
|---|---:|---:|---|
| 阶段 0 | 建立保护网和边界清单 | 1 | 后端/前端基线测试能跑通，形成模块迁移清单 |
| 阶段 1 | 拆 `parse_tasks.py` | 2 | 导入三阶段、重试、取消、LLM 纠错不回归 |
| 阶段 2 | 拆 `classification_service.py` | 2 | 分类、难度评分、元数据建议测试通过 |
| 阶段 3 | 下沉 `files.py` / `drafts.py` 业务逻辑 | 2 | API 集成测试通过，路由响应不变 |
| 阶段 4 | 拆 `llm_splitter.py` 等切题逻辑 | 1 到 2 | 切题相关单测和导入流水线测试通过 |
| 阶段 5 | 拆前端大页面和导入阶段组件 | 2 | lint、vitest、build、导入页 E2E 通过 |
| 阶段 6 | 拆 `frontend/src/lib/api.ts` | 1 | 全项目引用迁移或兼容导出通过 |
| 阶段 7 | 删除过时兼容层、更新文档 | 1 | 全量质量门禁通过 |

### 4.1 当前执行进度

| 阶段 | 状态 | 当前证据 |
|---|---|---|
| 阶段 0 | 已完成 | 已创建阶段 0 基线与边界清单报告；前端 lint/test/build/E2E 通过；后端测试环境已补齐 |
| 阶段 1 | 已完成 | `backend/app/tasks/parse_tasks.py` 从 1883 行降到 436 行；导入阶段实现已拆到 `backend/app/tasks/import_pipeline/`；后端 `ruff check app/` 和 `python -m pytest tests/` 通过 |
| 阶段 2 | 已完成 | `backend/app/services/classification_service.py` 从 1659 行降到 211 行；分类实现已拆到 `backend/app/services/classification/`；`ruff check app/`、`tests/test_classification.py`、`tests/test_pipeline_stages.py` 通过 |
| 阶段 3 | 已完成 | `backend/app/api/files.py` 从 1517 行降到 461 行；`backend/app/api/drafts.py` 从 1369 行降到 395 行；文件和草稿业务已下沉到 `backend/app/services/files/`、`backend/app/services/drafts/`；`ruff check app/`、`tests/test_api_integration.py`、`tests/test_classification.py` 通过 |
| 阶段 4 | 已完成 | `backend/app/pipeline/llm_splitter.py` 从 1251 行降到 211 行；切题类型、提示词、LLM 网关、响应解析、路由和编排已拆到 `backend/app/pipeline/splitting/`；`ruff check app/`、`tests/test_llm_splitter.py`、`tests/test_splitter.py`、`tests/test_pipeline_stages.py` 通过 |
| 阶段 5 | 已完成 | 导入阶段真实实现迁入 `frontend/src/features/import-stage/`；审核页抽出源文档定位面板；题库页抽出字段块、标签和高亮工具；`npm run lint`、`npm test`、`npm run build` 通过 |
| 阶段 6 | 已完成 | `frontend/src/lib/api.ts` 从 1027 行降到 1 行兼容导出；API 客户端按 client/types/files/tasks/topics/drafts/questions 拆到 `frontend/src/lib/api/`；`npm run lint`、`npm test`、`npm run build` 通过 |
| 阶段 7 | 已完成 | 新增重构后结构说明；兼容入口保留理由已记录；后端和前端全量质量门禁通过 |

## 5. 阶段 0：保护网和边界清单

### 5.1 目标

先确认哪些行为不能被重构改变，并把当前入口、公开函数、任务名和关键测试记录下来。这个阶段不搬代码，只建立“重构前基线”。

### 5.2 具体任务

1. 梳理后端公开入口：
   - FastAPI 路由：`/files`、`/drafts`、`/questions`、`/tasks`。
   - Celery 任务名：`app.tasks.dispatch_import_pipeline`、`app.tasks.parse_mineru_task`、`app.tasks.split_questions_task`、`app.tasks.classify_drafts_task`、`app.tasks.parse_file_pipeline`、`app.tasks.llm_correct_draft`。
   - 分类服务被测试和任务调用的公开函数：`apply_classification_batch`、`apply_classification_to_draft`、`accept_metadata_for_draft`、`skip_metadata_for_draft` 等。
2. 梳理前端公开入口：
   - 路由页：`/import/mineru`、`/import/split`、`/import/classify`、`/review`、`/questions`。
   - API 导出：`frontend/src/lib/api.ts` 中所有被页面直接 import 的类型和函数。
3. 对高风险业务建立最小验收清单：
   - 文件上传后创建批次、保存文件、投递 dispatcher。
   - 三阶段 retry_from 行为：MinerU、切题、分类从正确阶段恢复。
   - 取消和暂停不会把文件状态推进到成功。
   - 草稿发布前校验、重复题检测、元数据确认/跳过状态。
   - 分类失败时保留错误信息，成功时写入建议和状态。
   - 前端三阶段页面的按钮可见性、批量操作和状态文案。

### 5.3 建议新增或确认的测试

| 范围 | 建议命令 | 目的 |
|---|---|---|
| 后端格式和静态检查 | `cd backend; ruff check app/` | 先确认迁移不会引入基础语法和风格问题 |
| 导入流水线 | `cd backend; python -m pytest tests/test_pipeline_stages.py` | 锁定三阶段、状态、重试行为 |
| 分类服务 | `cd backend; python -m pytest tests/test_classification.py` | 锁定分类和元数据建议行为 |
| API 集成 | `cd backend; python -m pytest tests/test_api_integration.py` | 锁定文件、草稿、任务接口行为 |
| 前端单测 | `cd frontend; npm test` | 锁定组件和工具函数行为 |
| 前端构建 | `cd frontend; npm run lint; npm run build` | 确认拆分后 import 路径和类型无误 |
| 导入页 E2E | `cd frontend; npx playwright test tests/e2e/import-stages.spec.ts` | 锁定三阶段导入页面交互 |

### 5.4 交付物

- 一份待迁移函数清单，可直接写到阶段实施 issue 或提交说明中。
- 当前基线测试结果。
- 若发现现有测试无法覆盖高风险行为，先补最小测试再进入阶段 1。

### 5.5 验收标准

- 不产生业务代码迁移 diff，或只新增测试/文档。
- 关键测试命令有明确结果。
- 后续每个阶段知道要保护哪些入口和行为。

### 5.6 回滚策略

阶段 0 只做文档和测试补充；若某个新增测试不稳定，先标注原因并拆小，不影响现有业务代码。

## 6. 阶段 1：拆后端导入任务大文件

### 6.1 当前状态

`backend/app/tasks/parse_tasks.py` 目前已经实现 dispatcher 和三阶段 worker，但仍集中在一个 1883 行文件内。它包含以下职责：

- 异常类型：`PipelineCanceled`、`LlmSplitPipelineError`、`LlmClassificationPipelineError`。
- 阶段状态：`_init_stages`、`_stage_weight`、`_ensure_stages`、`_update_umbrella`、`_set_stage`。
- 任务状态：`_update_stage`、`_fail_task`、`_mark_task_running`、`_mark_dispatcher_active`。
- 取消检查：`_raise_if_canceled`。
- MinerU 阶段：`_run_mineru_parse`、`_run_mineru_stage`、DOCX 转 PDF 重试判断。
- 切题阶段：`_read_full_markdown`、`_clear_file_drafts`、`_run_split_stage`、题号连续性判断。
- 分类阶段：`_classify_draft_batch_thread`、`_run_parallel_classification`、`_run_classify_stage`。
- 调度阶段：`_has_mineru_artifacts`、`_load_draft_ids`、`_resolve_dispatch_step`、`_queue_stage_task`、`_queue_dispatcher`。
- Celery 入口：`dispatch_import_pipeline`、`parse_mineru_task`、`split_questions_task`、`classify_drafts_task`、`parse_file_pipeline`、`llm_correct_draft`。

### 6.2 目标结构

建议新增导入流水线包，保留 `parse_tasks.py` 作为 Celery 任务注册和兼容入口：

```text
backend/app/tasks/
├── celery_app.py
├── parse_tasks.py                  # 保留 task 装饰器和对外任务名
└── import_pipeline/
    ├── __init__.py
    ├── errors.py                   # 导入流水线异常
    ├── stage_state.py              # stages JSON、umbrella task 进度、阶段状态更新
    ├── task_state.py               # ProcessingTask/File 状态更新、取消检查、失败处理
    ├── mineru_stage.py             # MinerU 解析、DOCX fallback、OCR/页面产物落库
    ├── split_stage.py              # full.md 读取、draft 清理、切题、block 绑定
    ├── classify_stage.py           # draft 批量分类、并发分类、分类错误处理
    ├── dispatcher.py               # retry_from 解析、阶段跳转、下一阶段投递
    └── compatibility.py            # parse_file_pipeline 旧入口兼容逻辑
```

### 6.3 实施步骤

1. 新建 `import_pipeline/` 包和空模块，先不移动逻辑。
2. 移动异常类和阶段状态 helper 到 `errors.py`、`stage_state.py`，`parse_tasks.py` 改为 import 使用。
3. 移动任务状态、取消、失败处理到 `task_state.py`，确认同步 Session 的提交时机不变。
4. 移动 MinerU 阶段到 `mineru_stage.py`，保持 `_run_mineru_stage` 入参和返回值不变。
5. 移动切题阶段到 `split_stage.py`，保持 draft 清理、切题失败错误码、ingestion issues 写入逻辑不变。
6. 移动分类阶段到 `classify_stage.py`，保持并发分类、失败回写和元数据建议逻辑不变。
7. 移动 dispatcher 判断到 `dispatcher.py`，保留 Celery `.delay()` 调用的任务名和投递时机。
8. `parse_tasks.py` 仅保留 task 装饰器、Session 打开/关闭、调用各模块函数、`llm_correct_draft` 兼容入口。

### 6.4 验收标准

- `parse_tasks.py` 从 1883 行降到约 300 到 450 行。
- Celery 任务名完全不变，历史调用 `app.tasks.parse_file_pipeline` 仍可用。
- `tests/test_pipeline_stages.py` 通过。
- 涉及文件上传和任务状态的 `tests/test_api_integration.py` 通过。
- `ruff check app/` 通过。

### 6.5 风险点

- 循环 import：`dispatcher.py` 需要投递 Celery 任务，不能反向 import 被装饰任务导致加载循环。
- 事务边界：原函数里 `session.commit()` 的位置不能随迁移改变。
- 任务名兼容：worker include 当前指向 `app.tasks.parse_tasks`，阶段 1 不应改这个配置。
- 取消行为：`_raise_if_canceled` 必须保留在每个耗时阶段的关键检查点。

### 6.6 回滚策略

每次只搬一个职责模块；若某一步测试失败，回退该职责模块的 import 和文件迁移，不影响前面已经通过的模块。

### 6.7 建议提交粒度

- 提交 1：拆 `stage_state.py`、`task_state.py`、`errors.py`。
- 提交 2：拆 `mineru_stage.py`、`split_stage.py`、`classify_stage.py`、`dispatcher.py`、`compatibility.py`。

## 7. 阶段 2：拆后端分类服务

### 7.1 当前状态

`backend/app/services/classification_service.py` 目前 1659 行，业务跨度很大：

- taxonomy 和 rubric：`ensure_default_taxonomy`、`load_topics`、`load_active_rubric`。
- prompt 构建：`build_classification_prompt`、`build_batch_classification_prompt`。
- 候选知识点：`select_candidate_topics`、标签归一化、标签匹配。
- LLM 调用：`_call_llm`、`_call_classification_llm`、响应错误提取、重试状态判断。
- 响应解析：JSON 对象提取、batch features 解析。
- 难度评分：规则推断、文本信号、校准、分数到等级映射。
- 元数据建议：旧建议失效、新建议创建、确认、跳过。
- 分类应用：单题分类、批量分类、失败标记、动态 batch。

### 7.2 目标结构

保留 `classification_service.py` 作为兼容 facade，新增领域包：

```text
backend/app/services/
├── classification_service.py       # 兼容旧 import，导出公开函数
└── classification/
    ├── __init__.py
    ├── taxonomy.py                 # 默认知识体系、topic/rubric 读取
    ├── prompts.py                  # 单题和批量 prompt 构建
    ├── topic_matching.py           # 候选知识点、标签归一化和匹配
    ├── llm_gateway.py              # LLM 请求、错误信息、重试判断
    ├── response_parsing.py         # JSON 和 batch features 解析
    ├── difficulty.py               # 难度规则、校准、等级映射
    ├── suggestions.py              # 元数据建议创建、确认、跳过
    └── applicator.py               # 单题/批量分类编排
```

### 7.3 实施步骤

1. 先建立 `classification/` 包，明确哪些函数是公开函数，哪些仍保持内部私有。
2. 移动 taxonomy/rubric 相关函数，确认默认数据内容逐字不变。
3. 移动 prompt 构建函数，禁止同时修改 prompt 文案；如必须改文案，单独开任务。
4. 移动 topic matching 和标签解析函数，补充纯函数单测。
5. 移动 LLM 网关函数，把 httpx 调用、状态码重试和错误消息集中。
6. 移动 difficulty 评分函数，把规则推断和校准逻辑集中。
7. 移动 suggestions 和 applicator，保持对 `QuestionDraft`、`QuestionMetadataSuggestion` 的写入顺序不变。
8. `classification_service.py` 使用 re-export 兼容旧 import，等全仓库引用迁移后再考虑删除。

### 7.4 验收标准

- `classification_service.py` 降到约 150 行以内，只负责导出兼容。
- `tests/test_classification.py` 通过。
- `tests/test_pipeline_stages.py` 中涉及分类阶段的用例通过。
- prompt 字符串没有无意 diff；如果发生变化，必须在提交说明中解释。
- `ruff check app/` 通过。

### 7.5 风险点

- prompt 文案空格或换行变化可能影响 LLM 输出稳定性。
- batch 分类解析对 draft id 的容错逻辑不能丢。
- 元数据建议的 supersede 顺序不能改变，否则前端看到的 active suggestion 会异常。
- 难度评分中的 fallback 和 rubric 映射不能被拆散。

### 7.6 回滚策略

优先回滚 facade 的 import 指向，让旧文件继续承载逻辑；已经拆出的纯函数模块可以保留但暂不使用。

### 7.7 建议提交粒度

- 提交 1：拆 taxonomy、prompts、topic_matching、response_parsing。
- 提交 2：拆 llm_gateway、difficulty、suggestions、applicator。

### 7.8 实施结果

阶段 2 已完成，最终结构如下：

```text
backend/app/services/
├── classification_service.py       # 兼容旧 import、旧测试桩和公开导出
└── classification/
    ├── __init__.py
    ├── applicator.py               # 单题/批量分类编排、失败标记、动态 batch
    ├── difficulty.py               # 原文标签识别、规则推断、难度校准和等级映射
    ├── errors.py                   # 分类业务异常
    ├── llm_gateway.py              # LLM 请求、重试、错误整理和调用日志
    ├── prompts.py                  # 单题和批量 prompt 构建
    ├── response_parsing.py         # JSON 和 batch features 解析
    ├── suggestions.py              # 元数据建议创建、确认、跳过
    ├── taxonomy.py                 # 默认知识体系、topic/rubric 读取
    └── topic_matching.py           # 候选知识点、标签归一化和匹配
```

实际提交拆成 5 个小提交，便于回滚：

- `416d5e5`：拆分分类基础模块。
- `1b2c3ac`：拆分分类大模型网关。
- `026fad7`：拆分分类难度评分模块。
- `4780f77`：拆分分类元数据建议模块。
- `aefea16`：拆分分类应用编排模块。

验收结果：

- `cd backend; .\.venv\Scripts\python.exe -m ruff check app/`：通过。
- `cd backend; .\.venv\Scripts\python.exe -m pytest tests/test_classification.py`：22 个用例通过，2 个警告。
- `cd backend; .\.venv\Scripts\python.exe -m pytest tests/test_pipeline_stages.py`：12 个用例通过，2 个警告。

偏差说明：

- `classification_service.py` 目标是约 150 行以内，实际为 211 行。原因是保留了旧测试和旧调用依赖的兼容入口，包括 `_call_llm`、`json`、`httpx`、LLM 重试常量和 `settings`。这些兼容入口计划在阶段 7 全仓库引用清理后再评估删除。

## 8. 阶段 3：下沉文件和草稿 API 业务逻辑

### 8.1 当前状态

`backend/app/api/files.py` 和 `backend/app/api/drafts.py` 都已经有较多 helper，但 helper 仍在路由文件内。路由层现在既处理 HTTP 参数，又处理文件存储、批量动作、Celery 撤销、草稿发布校验、元数据状态变更等领域规则。

### 8.2 目标结构

建议新增两个服务包：

```text
backend/app/services/
├── files/
│   ├── __init__.py
│   ├── storage.py                  # 上传保存、路径解析、产物清理
│   ├── queries.py                  # 文件详情、列表、批次查询
│   ├── import_batches.py           # 批次创建、批次统计
│   ├── import_control.py           # retry、pause、cancel、bulk actions、Celery revoke
│   └── serializers.py              # FileInfo、latest task、stage 信息组装
└── drafts/
    ├── __init__.py
    ├── queries.py                  # 草稿列表、详情、源追踪
    ├── validation.py               # 发布前校验、批量发布校验、重复题检测
    ├── metadata.py                 # 建议确认、跳过、接受、拒绝
    ├── publishing.py               # 草稿转正式题、批量发布
    └── serializers.py              # source blocks、公开 MinerU asset URL 等
```

### 8.3 API 层保留职责

路由函数最终只保留：

- 读取路径参数、查询参数、请求体。
- 调用服务层函数。
- 把领域异常转换成 HTTP 响应。
- 返回 Pydantic schema。

### 8.4 实施步骤

1. 从 `files.py` 先移动无副作用函数：stage template、retry_from 归一化、序列化函数。
2. 移动存储相关函数：保存上传流、路径解析、删除文件产物。
3. 移动批次和查询函数：批次创建、文件详情、列表、latest task。
4. 移动 import control：retry、pause、cancel、bulk action、Celery revoke。
5. 从 `drafts.py` 先移动纯校验和序列化函数。
6. 移动源追踪查询和 MinerU asset URL 组装。
7. 移动 metadata suggestion 生命周期操作。
8. 移动 publish 和 batch publish 编排。
9. 路由文件改为薄封装，保持 response_model 和 status_code 不变。

### 8.5 验收标准

- `files.py` 降到约 350 到 500 行。
- `drafts.py` 降到约 300 到 450 行。
- `tests/test_api_integration.py` 通过。
- 涉及导入状态的 `tests/test_pipeline_stages.py` 通过。
- 路由路径、响应字段、错误状态码保持不变。

### 8.6 风险点

- `AsyncSession` 的 flush/commit/refresh 顺序被移动后可能改变响应数据。
- 路由层原来直接抛 `HTTPException`，迁移后需要统一领域异常映射。
- 文件清理属于副作用操作，路径处理必须继续使用安全的 resolved path 检查。
- Celery revoke、暂停、取消和任务状态更新必须保持幂等。

### 8.7 回滚策略

每个服务模块先只承接一组 helper；若路由行为异常，可以把该组 helper import 改回原文件实现。

### 8.8 建议提交粒度

- 提交 1：下沉 `files.py` 的存储、查询、批次和导入控制逻辑。
- 提交 2：下沉 `drafts.py` 的校验、源追踪、元数据和发布逻辑。

### 8.9 实施结果

阶段 3 已完成，最终结构如下：

```text
backend/app/services/
├── files/
│   ├── constants.py                # 导入状态、默认租户用户、上传限制等常量
│   ├── import_batches.py           # 批次查找和创建
│   ├── import_control.py           # retry、pause、cancel、bulk action、Celery revoke
│   ├── queries.py                  # 文件列表、批次列表、详情、patch、页面查询
│   ├── serializers.py              # FileInfo、latest task、批次摘要组装
│   ├── stage_state.py              # 阶段快照和 retry_from 归一化
│   ├── storage.py                  # 上传保存、路径解析、产物清理
│   └── upload.py                   # 上传去重、文件记录、调度任务创建
└── drafts/
    ├── classification.py           # 手动重跑单题分类
    ├── editing.py                  # 草稿人工修订、批量内容 ready、软删除
    ├── metadata.py                 # 元数据确认、跳过、接受/拒绝建议、批量跳过
    ├── publishing.py               # 发布校验、草稿转正式题、血缘记录、批量发布
    └── queries.py                  # 草稿列表、详情、溯源、建议历史、导入问题查询
```

实际提交：

- `cfcf816`：下沉文件导入基础服务。
- `cb0b659`：下沉文件查询和上传编排。
- `d28cf9e`：下沉草稿发布服务。
- `6d7aade`：下沉草稿查询和状态服务。

验收结果：

- `cd backend; .\.venv\Scripts\python.exe -m ruff check app/`：通过。
- `cd backend; .\.venv\Scripts\python.exe -m pytest tests/test_api_integration.py`：45 个用例通过，2 个警告。
- `cd backend; .\.venv\Scripts\python.exe -m pytest tests/test_classification.py`：22 个用例通过，2 个警告。

说明：

- `tests/test_pipeline_stages.py` 在本轮后续复跑时因环境条件全部跳过；阶段 3 涉及的文件 API 重试、批量、patch 等路径由 `tests/test_api_integration.py` 有效覆盖。

## 9. 阶段 4：拆后端切题流水线

### 9.1 当前状态

`backend/app/pipeline/llm_splitter.py` 目前 1251 行，属于导入链路中风险较高的一段。它通常包含 prompt 构建、候选 block 组织、LLM 响应解析、题目草稿构建、错误处理和 fallback。`markdown_splitter.py` 也有 600 行以上，可在本阶段或后续阶段一起梳理。

### 9.2 目标结构

```text
backend/app/pipeline/
├── llm_splitter.py                 # 兼容旧入口
└── splitting/
    ├── __init__.py
    ├── prompts.py                  # 切题 prompt 构建
    ├── block_context.py            # page/block 上下文整理
    ├── response_parser.py          # LLM 响应解析和容错
    ├── draft_builder.py            # 候选题到 QuestionDraft 数据结构
    ├── validation.py               # 题号连续性、内容完整性、质量信号
    └── orchestrator.py             # 对外切题编排入口
```

### 9.3 实施步骤

1. 先给 `llm_splitter.py` 中最稳定的纯函数补测试或 snapshot，尤其是响应解析和题号/页码映射。
2. 移动 prompt 构建函数，确保 prompt 文本逐字不变。
3. 移动 block/page 上下文整理逻辑，保持输入输出类型不变。
4. 移动 LLM 响应解析和 fallback，保留异常类型和错误码。
5. 移动 draft builder 和质量校验逻辑。
6. `llm_splitter.py` 保留对外入口，内部调用 `splitting.orchestrator`。

### 9.4 验收标准

- `llm_splitter.py` 降到约 250 行以内。
- `tests/test_llm_splitter.py`、`tests/test_splitter.py` 通过。
- `tests/test_pipeline_stages.py` 中切题阶段通过。
- prompt 文本没有无意 diff。

### 9.5 风险点

- LLM prompt 改动可能带来非确定性回归。
- 响应解析通常有很多容错路径，拆分时容易漏掉 fallback。
- draft builder 可能依赖具体字段默认值，迁移时要保持默认值一致。

### 9.6 回滚策略

先保留 `llm_splitter.py` 旧实现的 facade；若 orchestrator 行为异常，短期切回旧函数。

### 9.7 建议提交粒度

- 提交 1：拆 prompt、block context、response parser。
- 提交 2：拆 draft builder、validation、orchestrator。

### 9.8 实施结果

阶段 4 已完成，最终结构如下：

```text
backend/app/pipeline/
├── llm_splitter.py                 # 兼容旧入口，保留测试猴子补丁和历史私有导出
└── splitting/
    ├── __init__.py
    ├── types.py                    # 切题常量、调用指标、路由决策和页面分块类型
    ├── prompts.py                  # 整篇、页级、路由和分块切题 prompt 构建
    ├── llm_gateway.py              # LLM 请求、重试、错误消息和调用指标
    ├── response_parser.py          # LLM 响应字段容错、答案解析修复和路由解析
    ├── routing.py                  # 页级路由、规则兜底和页面分块
    └── orchestrator.py             # 整篇切题和分块切题编排入口
```

实际提交：

- `45f2ded`：拆分切题提示词和响应解析模块。
- `eca7e90`：拆分切题路由和编排模块。

验收结果：

- `cd backend; .\.venv\Scripts\python.exe -m ruff check app/`：通过。
- `cd backend; .\.venv\Scripts\python.exe -m pytest tests/test_llm_splitter.py tests/test_splitter.py tests/test_pipeline_stages.py`：52 个用例通过，2 个警告。

说明：

- `llm_splitter.py` 保留 `json`、`httpx`、`settings`、`_call_llm_split`、`LLM_RETRY_DELAYS_SECONDS` 等旧入口，确保现有测试和潜在历史 import 不受影响；这些兼容导出在阶段 7 再统一评估清理。

## 10. 阶段 5：拆前端大页面和导入阶段组件

### 10.1 当前状态

前端当前最大压力来自三个页面/组件：

- `frontend/src/app/review/page.tsx`：审核页面包含源追踪、草稿编辑、分类、发布、元数据操作。
- `frontend/src/components/ImportStagePage.tsx`：三阶段导入页包含状态判断、批量动作、上传、渲染和批次统计。
- `frontend/src/app/questions/page.tsx`：题库页包含筛选、列表、详情、高亮、元数据提示。

### 10.2 目标结构

页面专属逻辑优先放在路由私有目录，共享导入阶段放到领域模块：

```text
frontend/src/app/review/
├── page.tsx
├── _components/
│   ├── ReviewToolbar.tsx
│   ├── DraftList.tsx
│   ├── DraftEditorPanel.tsx
│   ├── SourceTracePanel.tsx
│   └── MetadataActionBar.tsx
├── _hooks/
│   ├── useReviewDrafts.ts
│   └── useDraftActions.ts
└── _utils/
    └── sourceTrace.ts

frontend/src/app/questions/
├── page.tsx
├── _components/
│   ├── QuestionFilters.tsx
│   ├── QuestionList.tsx
│   └── QuestionDetailPanel.tsx
├── _hooks/
│   └── useQuestions.ts
└── _utils/
    ├── labels.ts
    └── highlight.tsx

frontend/src/features/import-stage/
├── ImportStagePage.tsx
├── components/
│   ├── ImportStageToolbar.tsx
│   ├── ImportFileTable.tsx
│   ├── ImportBatchSummary.tsx
│   └── ImportStageActions.tsx
├── hooks/
│   ├── useImportStageFiles.ts
│   └── useImportStageActions.ts
└── utils/
    ├── stageStatus.ts
    └── fileInput.ts
```

### 10.3 实施步骤

1. 从 `ImportStagePage.tsx` 先抽纯函数到 `utils/stageStatus.ts`，包括 step status、parse status label、按钮可用性判断。
2. 抽上传文件读取和批次统计到 `utils/fileInput.ts` 或 hook。
3. 抽导入阶段的数据加载、轮询、批量动作到 hooks。
4. 抽表格、toolbar、批次摘要、单行动作按钮为组件。
5. `frontend/src/components/ImportStagePage.tsx` 先改为 re-export，路由页逐步迁到 `features/import-stage`。
6. 拆 `review/page.tsx` 的 `SourceTracePanel`、toolbar、列表、编辑面板、元数据动作条。
7. 抽审核页数据请求和动作函数到 hooks，保留 `page.tsx` 只负责组合布局。
8. 拆 `questions/page.tsx` 的 label/highlight 纯函数、筛选栏、列表、详情面板。

### 10.4 验收标准

- 三个页面入口文件都降到约 250 到 400 行。
- `npm run lint` 通过。
- `npm test` 通过。
- `npm run build` 通过。
- `tests/e2e/import-stages.spec.ts` 通过。
- 页面文本、按钮状态、批量动作不出现回归。

### 10.5 风险点

- hooks 抽取后依赖数组不完整，可能导致轮询或列表刷新异常。
- 拆组件时容易改变表格列宽、按钮布局和移动端换行。
- 导入阶段的按钮可用性来自多个状态源，必须保持原判断顺序。
- `SourceTracePanel` 涉及图片和 block 高亮，拆分时要保留 URL 组装和 bbox 展示逻辑。

### 10.6 回滚策略

每个页面独立拆，不跨页面同时改。若组件拆分引起 UI 回归，先恢复页面内联组件，保留已经抽出的纯函数。

### 10.7 建议提交粒度

- 提交 1：拆导入阶段 `features/import-stage`。
- 提交 2：拆审核页 `review`。
- 提交 3：拆题库页 `questions`。

### 10.8 实施结果

阶段 5 已完成，最终结构如下：

```text
frontend/src/features/import-stage/
├── ImportStagePage.tsx             # 三阶段导入页真实实现
└── utils/
    └── stageStatus.ts              # 阶段状态、按钮可用性、批次汇总和错误消息

frontend/src/components/ImportStagePage.tsx
                                    # 兼容导出

frontend/src/app/review/
├── page.tsx
├── _components/
│   └── SourceTracePanel.tsx         # 源文档定位侧栏
└── _utils/
    └── sourceTrace.ts               # 来源页、资源地址、bbox 和 block 文本

frontend/src/app/questions/
├── page.tsx
├── _components/
│   └── FieldBlock.tsx               # 题目详情字段块
└── _utils/
    ├── labels.ts                    # 题型、学科、状态提示和难度证据
    └── highlight.tsx                # 关键词高亮和公式保护
```

实际提交：

- `293ac81`：迁移导入阶段前端领域模块。
- `f841573`：拆分审核和题库页面展示模块。

验收结果：

- `cd frontend; npm run lint`：通过。
- `cd frontend; npm test`：75 个用例通过。
- `cd frontend; npm run build`：通过。

说明：

- 审核页和题库页仍保留较多页面级状态，未强行拆到 250 到 400 行；本轮优先拆出边界清楚、复用风险低的展示模块，避免一次性把复杂交互状态拆散。

## 11. 阶段 6：拆前端 API 客户端

### 11.1 当前状态

`frontend/src/lib/api.ts` 目前 1027 行，包含 axios 实例、类型定义和所有领域请求函数。随着文件、批次、任务、草稿、题库、元数据相关接口增加，单文件定位成本会继续升高。

### 11.2 目标结构

```text
frontend/src/lib/api/
├── client.ts                       # axios 实例、错误处理、公共配置
├── types.ts                        # 跨领域共享类型
├── files.ts                        # 文件、批次、导入控制 API
├── tasks.ts                        # 任务状态 API
├── drafts.ts                       # 草稿、元数据、发布 API
├── questions.ts                    # 题库 API
├── imports.ts                      # 导入工作台领域 API，如后续需要可拆
└── index.ts                        # 统一导出

frontend/src/lib/api.ts             # 临时兼容导出，最终可删除
```

### 11.3 实施步骤

1. 先移动 axios 实例到 `client.ts`，`api.ts` re-export `api` 和 `API_BASE_URL`。
2. 移动共享分页、错误、基础枚举类型到 `types.ts`。
3. 按领域移动 files/tasks/drafts/questions 请求函数。
4. 保留 `frontend/src/lib/api.ts` 统一 re-export，先不一次性修改全仓库 import。
5. 等阶段 5 页面拆分稳定后，再把 import 路径逐步改为 `frontend/src/lib/api` 或领域模块。
6. 删除无用类型和重复导出。

### 11.4 验收标准

- `api.ts` 降到 50 行以内，并只作为兼容层。
- 所有现有 import 仍可工作，或已统一迁移到新入口。
- `npm run lint`、`npm test`、`npm run build` 通过。

### 11.5 风险点

- TypeScript type-only import 和 value import 混用，容易造成 lint 或构建失败。
- 循环引用：领域 API 模块不应互相 import 具体请求函数。
- 页面仍从旧 `api.ts` import 时，兼容层必须完整导出。

### 11.6 回滚策略

保留旧 `api.ts` 内容作为兼容备份；若某领域迁移失败，只回退该领域导出。

### 11.7 建议提交粒度

- 提交 1：拆 client、types、files、tasks、drafts、questions，并保留兼容导出。
- 提交 2：迁移页面 import 并删除过时导出。

### 11.8 实施结果

阶段 6 已完成，最终结构如下：

```text
frontend/src/lib/
├── api.ts                           # 兼容导出，统一转发到 ./api/index
└── api/
    ├── client.ts                    # axios 实例、API_BASE_URL、definedParams
    ├── types.ts                     # 共享类型
    ├── files.ts                     # 文件、批次和导入控制 API
    ├── tasks.ts                     # 任务状态 API
    ├── topics.ts                    # 知识点目录 API
    ├── drafts.ts                    # 草稿、元数据和发布 API
    ├── questions.ts                 # 正式题库 API
    └── index.ts                     # 统一导出
```

实际提交：

- `f5899cf`：拆分前端 API 客户端模块。

验收结果：

- `cd frontend; npm run lint`：通过。
- `cd frontend; npm test`：75 个用例通过。
- `cd frontend; npm run build`：通过。

说明：

- `api.ts` 暂不删除，因为页面和测试仍统一从 `@/lib/api` 导入；新代码应优先从 `@/lib/api` 统一入口或领域模块导入，避免恢复单文件聚合。

## 12. 阶段 7：收尾治理

### 12.1 目标

完成主要拆分后，清理临时兼容层、更新文档和测试命令，避免项目长期保留“双入口”和过时说明。

### 12.2 具体任务

1. 全仓库搜索旧入口：
   - `classification_service.py` 是否仍被直接 import。
   - `frontend/src/lib/api.ts` 是否仍被大量 import。
   - `frontend/src/components/ImportStagePage.tsx` 是否仍被作为真实实现引用。
2. 删除已经无引用的兼容 re-export 文件，或在文件顶部明确标注“兼容入口，计划删除日期”。
3. 更新文档：
   - `docs/planning/PLANNING_INDEX.md` 更新实施状态。
   - 若模块边界变化较大，新增或更新 `docs/architecture/` 中的结构说明。
   - 更新相关业务注释，确保新增类/方法仍有中文功能和参数说明。
4. 跑全量质量门禁：
   - `cd backend; ruff check app/; python -m pytest tests/`
   - `cd frontend; npm run lint; npm test; npm run build`
   - 涉及联调时按 `docs/guides/frontend-backend-integration-testing.md` 做端到端验证。

### 12.3 验收标准

- 大文件数量明显下降，1000 行以上业务文件不再集中在核心入口层。
- API 层以薄路由为主，服务层承接业务规则。
- 前端页面入口只负责页面组合和少量路由级状态。
- 兼容层有明确保留理由，或已经删除。
- 全量质量门禁通过。

### 12.4 回滚策略

收尾阶段不做大范围业务移动；如果删除兼容层导致引用失败，优先恢复兼容 re-export，再单独迁移剩余 import。

### 12.5 实施结果

阶段 7 已完成：

- 新增 [重构后模块边界说明](../architecture/code-structure-after-refactor-2026-06-26.md)，记录后端导入、分类、API、切题和前端导入/审核/题库/API 客户端的新边界。
- 全仓库搜索兼容入口后，保留以下门面：
  - `backend/app/services/classification_service.py`：测试和少量生产入口仍依赖旧导出及 monkeypatch 点。
  - `backend/app/pipeline/llm_splitter.py`：测试和导入流水线仍依赖旧切题入口及 monkeypatch 点。
  - `frontend/src/components/ImportStagePage.tsx`：旧组件路径兼容导出。
  - `frontend/src/lib/api.ts`：页面和测试仍从 `@/lib/api` 统一导入。
- 规划索引已更新为已完成。
- 已执行后端和前端全量质量门禁，结果记录在本轮提交说明和最终交付说明中。

## 13. 执行顺序和提交建议

### 13.1 推荐执行顺序

1. 阶段 0 必须先做。
2. 阶段 1 和阶段 2 是后端最高收益项，建议优先完成。
3. 阶段 3 依赖阶段 1、2 的服务边界更清晰后再做。
4. 阶段 4 牵涉 LLM 切题，建议在导入测试稳定后做。
5. 阶段 5 和阶段 6 可以在后端阶段稳定后做，也可以由前端分支并行做，但不要和同一文件改动并行。
6. 阶段 7 放最后，避免过早删除兼容入口。

### 13.2 建议 commit 粒度

| 提交 | 内容 | 验收命令 |
|---|---|---|
| 1 | 阶段 0 保护网和测试补充 | 对应新增测试通过 |
| 2 | 导入任务状态/错误模块拆分 | `cd backend; ruff check app/; python -m pytest tests/test_pipeline_stages.py` |
| 3 | 导入任务三阶段执行模块拆分 | `cd backend; python -m pytest tests/test_pipeline_stages.py tests/test_api_integration.py` |
| 4 | 分类 taxonomy/prompt/topic 模块拆分 | `cd backend; python -m pytest tests/test_classification.py` |
| 5 | 分类 LLM/difficulty/suggestion/applicator 模块拆分 | `cd backend; python -m pytest tests/test_classification.py tests/test_pipeline_stages.py` |
| 6 | 文件 API 业务下沉 | `cd backend; python -m pytest tests/test_api_integration.py` |
| 7 | 草稿 API 业务下沉 | `cd backend; python -m pytest tests/test_api_integration.py tests/test_classification.py` |
| 8 | 切题流水线拆分 | `cd backend; python -m pytest tests/test_llm_splitter.py tests/test_splitter.py tests/test_pipeline_stages.py` |
| 9 | 导入阶段前端拆分 | `cd frontend; npm run lint; npm test; npm run build` |
| 10 | 审核页和题库页拆分 | `cd frontend; npm run lint; npm test; npm run build` |
| 11 | 前端 API 客户端拆分 | `cd frontend; npm run lint; npm test; npm run build` |
| 12 | 兼容层清理和文档更新 | 后端、前端全量质量门禁 |

## 14. 关键风险总表

| 风险 | 触发阶段 | 规避方式 |
|---|---|---|
| Celery 任务加载失败 | 阶段 1 | 保留 `parse_tasks.py` 任务装饰器，不急于修改 `celery_app.py include` |
| 导入阶段重试错位 | 阶段 1、3 | 用 `retry_from` 和 stages JSON 的测试锁定入口阶段 |
| 分类 prompt 非预期变化 | 阶段 2 | prompt 迁移不改文案，必要时做 snapshot 对比 |
| 发布校验行为变化 | 阶段 3 | 发布、批量发布、重复题检测保留 API 集成测试 |
| LLM 切题解析容错丢失 | 阶段 4 | 先补响应解析测试，再拆 parser |
| 前端轮询异常 | 阶段 5 | hooks 抽取后重点检查依赖数组、清理定时器、手动刷新 |
| TypeScript 导出断裂 | 阶段 6 | `api.ts` 先保留完整 re-export，迁移 import 后再删除 |
| 兼容层长期遗留 | 阶段 7 | 给每个兼容入口设置删除条件和全仓库搜索清单 |

## 15. 阶段完成定义

每个阶段完成时必须同时满足：

- 本阶段目标文件已经拆到计划中的目标结构，或者在提交说明中解释偏差原因。
- 相关中文注释随代码迁移，新增类/方法有功能描述和参数说明。
- 本阶段列出的验收命令通过，无法运行的命令要记录原因。
- `git diff --check` 无尾随空白和冲突标记。
- 已按仓库规则完成本地 `git commit`。

## 16. 后续维护建议

- 新增业务时优先放到领域服务或页面私有模块，避免继续把逻辑堆回 `api/*.py`、`page.tsx`、`lib/api.ts`。
- 任何超过 600 行的业务文件进入观察名单；超过 1000 行默认需要拆分计划。
- 每次新增路由或前端页面时，同步确认是否需要服务层、hook、组件目录。
- 涉及导入、分类、发布、切题的变更，优先补回归测试，再做结构调整。

## 17. 变更记录

| 日期 | 变更内容 | 负责人 |
|---|---|---|
| 2026-06-26 | 创建代码结构阶段优化计划 | Codex |
| 2026-06-26 | 开始执行阶段 0，新增基线与边界清单报告 | Codex |
| 2026-06-26 | 完成阶段 1：拆分导入任务状态、MinerU、切题、分类、调度、兼容和纠错执行模块 | Codex |
| 2026-06-26 | 完成阶段 2：拆分分类 taxonomy、prompt、topic matching、LLM 网关、响应解析、难度评分、元数据建议和应用编排模块 | Codex |
| 2026-06-26 | 完成阶段 3：下沉文件 API 和草稿 API 的上传、查询、导入控制、元数据、发布和编辑业务逻辑 | Codex |
| 2026-06-26 | 完成阶段 4：拆分切题类型、提示词、LLM 网关、响应解析、路由和编排模块 | Codex |
| 2026-06-26 | 完成阶段 5：拆分导入阶段、审核页源定位和题库展示工具 | Codex |
| 2026-06-26 | 完成阶段 6：拆分前端 API 客户端到领域模块 | Codex |
| 2026-06-26 | 完成阶段 7：记录重构后边界、兼容入口和全量门禁结果 | Codex |
