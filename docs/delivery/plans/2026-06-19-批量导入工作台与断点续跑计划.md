# 批量导入工作台与断点续跑计划

**创建时间**: 2026-06-19  
**状态**: 🟡 规划中  
**优先级**: P0  
**目标版本**: 导入流程三段式拆分后的下一轮核心迭代  
**问题来源**: 当前导入页只支持单文件卡片级操作，不能支撑 100 份讲义批量导入、隔天继续、批量取消/重试/推进等真实工作流。

## 1. 背景

当前系统已经把导入流程拆成：

```text
MinerU 解析 -> 切题 -> 分类 -> 审核
```

但前端仍然是“阶段页 + 文件卡片 + 单文件操作”的形态。这个形态能验证阶段拆分是否存在，却不能支撑真实批量工作：

- 用户导入 100 份文件时，不能逐个点取消、重试、继续。
- 前端待上传队列只存在于浏览器内存，刷新后未上传列表丢失。
- 导入任务没有“批次”概念，用户第二天回来不知道昨天那批处理到哪里。
- 页面用大卡片堆叠，100 份文件不可扫描、不可筛选、不可批量操作。
- 断点续跑依赖单文件状态，缺少批次级“继续未完成”入口。
- 上传、MinerU、切题、分类、审核之间缺少统一进度总览。

因此下一阶段目标不是美化页面，而是把导入能力升级成真正的**批量导入工作台**。

## 2. 目标

### 2.1 用户目标

用户应该能完成以下真实工作：

1. 一次选择 100 份讲义文件或整个文件夹。
2. 系统创建一个可恢复的导入批次。
3. 用户关闭浏览器、重启服务、第二天回来，仍能看到这批文件的当前状态。
4. 用户可以一键继续未完成项。
5. 用户可以批量取消、暂停、重试、推进到下一阶段。
6. 用户可以按失败、待 MinerU、待切题、待分类、待审核筛选文件。
7. 用户不需要查后端就能知道系统当前是否在运行、卡在哪里、失败多少、下一步能做什么。

### 2.2 工程目标

1. 后端持久化批次和批次内文件关系。
2. 所有批量操作通过后端 API 执行，不依赖前端内存状态。
3. 前端刷新后完全从后端恢复展示。
4. 阶段任务可按文件当前产物自动跳过已完成步骤。
5. 先支持“已上传文件的断点续跑”，再规划真正的“分片断点续传”。

## 3. 非目标

本计划第一阶段不做：

- 真正的大文件分片上传协议。
- 多租户批次权限复杂化。
- 批次间优先级调度。
- 复杂队列限流 UI。
- 审核页深度重构。

这些可以在批量工作台稳定后继续迭代。

## 4. 核心概念

### 4.1 导入批次 ImportBatch

每次用户选择一批文件并提交后，系统创建一个批次。

批次是用户恢复工作的入口，而不是临时 UI 分组。

示例字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | UUID | 批次 ID |
| `name` | string | 默认使用时间生成，可允许用户改名 |
| `status` | enum | `draft` / `running` / `paused` / `completed` / `failed` / `canceled` |
| `total_files` | int | 批次文件总数 |
| `uploaded_count` | int | 已上传文件数 |
| `mineru_done_count` | int | MinerU 完成数 |
| `split_done_count` | int | 切题完成数 |
| `classify_done_count` | int | 分类完成数 |
| `review_pending_count` | int | 待审核数 |
| `failed_count` | int | 失败数 |
| `canceled_count` | int | 已取消数 |
| `created_at` | datetime | 创建时间 |
| `updated_at` | datetime | 更新时间 |

### 4.2 批次文件 ImportBatchFile

批次和文件的关系表。一个文件原则上属于一个导入批次。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | UUID | 关系 ID |
| `batch_id` | UUID | 批次 ID |
| `file_id` | UUID | 后端文件 ID |
| `original_path` | string | 用户选择时的相对路径 |
| `display_order` | int | 批次内排序 |
| `upload_status` | enum | `pending` / `uploaded` / `failed` |
| `last_action` | string | 最近一次批量操作 |
| `last_error` | text | 最近错误摘要 |

### 4.3 文件阶段状态

单个文件继续沿用现有：

- `File.parse_status`
- `ProcessingTask.stages`
- `QuestionDraft`
- `ParsedPage`
- `OcrBlock`

批次只做聚合，不替代文件状态。

## 5. 断点能力分层

需要明确“断点续跑”和“断点续传”不是同一件事。

### 5.1 P0: 已上传文件断点续跑

已上传到后端的文件，任何时候都可以继续：

- 已完成 MinerU 的文件，不再重新 MinerU，直接可进入切题。
- 已完成切题的文件，不再重新切题，直接可进入分类。
- 已完成分类的文件，进入审核区。
- 失败文件保留错误原因，可批量重试对应阶段。

这是本计划 P0 必须完成的能力。

### 5.2 P1: 上传清单恢复

用户选择 100 份文件后，系统尽早创建批次草稿和文件清单。

如果上传过程中刷新页面：

- 已上传文件保留。
- 未上传文件显示为 `pending_upload`。
- 用户需要重新选择同一个文件夹后，系统通过 `original_path + size + hash` 匹配未上传项并继续上传。

这是实用层面的“上传恢复”，不等同于分片续传。

### 5.3 P2: 分片断点续传

对大文件做 chunk upload：

- 文件按 chunk 上传。
- 后端记录每个 chunk 状态。
- 刷新后只补传缺失 chunk。
- 上传完成后合并为文件记录。

这是真正意义的断点续传，后续单独设计。

## 6. 后端 API 设计

### 6.1 批次 CRUD

```http
POST /api/v1/import-batches
GET  /api/v1/import-batches
GET  /api/v1/import-batches/{batch_id}
PATCH /api/v1/import-batches/{batch_id}
```

`POST /import-batches` 创建批次草稿：

```json
{
  "name": "2026-06-19 集合讲义导入",
  "source": "manual_upload"
}
```

返回：

```json
{
  "batch_id": "...",
  "status": "draft",
  "created_at": "..."
}
```

### 6.2 批次文件上传

```http
POST /api/v1/import-batches/{batch_id}/files
```

表单字段：

- `file`
- `original_path`
- `subject`
- `stage`
- `license_type`

上传成功后：

- 创建或复用 `File`
- 创建 `ImportBatchFile`
- 默认只投递 MinerU 阶段，目标为 `mineru`

### 6.3 批量操作

```http
POST /api/v1/import-batches/{batch_id}/actions
```

请求：

```json
{
  "action": "continue_unfinished",
  "file_ids": ["..."],
  "filters": {
    "stage": "split",
    "status": "failed"
  }
}
```

支持动作：

| action | 说明 |
| --- | --- |
| `continue_unfinished` | 按每个文件当前状态自动投递下一阶段 |
| `run_mineru` | 批量运行 MinerU |
| `run_split` | 批量运行切题 |
| `run_classify` | 批量运行分类 |
| `retry_failed` | 批量重试失败项 |
| `pause` | 批量暂停运行中任务 |
| `cancel_import` | 批量取消导入 |
| `clear_canceled` | 清理已取消项 |
| `clear_failed` | 清理失败项 |

返回：

```json
{
  "accepted": 37,
  "skipped": 4,
  "failed": 1,
  "items": [
    {
      "file_id": "...",
      "result": "accepted",
      "task_id": "..."
    }
  ]
}
```

### 6.4 批次聚合状态

```http
GET /api/v1/import-batches/{batch_id}/summary
```

返回：

```json
{
  "batch_id": "...",
  "total_files": 100,
  "by_stage": {
    "upload": {"pending": 3, "failed": 1, "done": 96},
    "mineru": {"pending": 10, "running": 2, "failed": 4, "done": 80},
    "split": {"pending": 30, "running": 1, "failed": 5, "done": 44},
    "classify": {"pending": 20, "running": 0, "failed": 2, "done": 22},
    "review": {"pending": 22}
  },
  "can_continue": true,
  "has_running_tasks": true
}
```

## 7. 后端调度规则

### 7.1 继续未完成

`continue_unfinished` 对每个文件执行：

1. 如果文件已 `review_pending` / `published` / `archived`，跳过。
2. 如果没有 MinerU 产物，投递 `parse_mineru_task(target_step=mineru)`。
3. 如果有 MinerU 产物但没有草稿，投递 `split_questions_task(target_step=split)`。
4. 如果有草稿但未分类完成，投递 `classify_drafts_task(target_step=classify)`。
5. 如果当前已有 running task，不重复投递。
6. 如果失败，按失败阶段选择对应 retry_from。

### 7.2 批量取消

批量取消必须：

- 对每个运行中任务调用现有取消逻辑。
- 标记文件为 canceled 或 failed/canceled 等现有可恢复状态。
- 清理临时产物时必须尊重已发布题目，不删除正式题库数据。
- 返回逐项结果，不能因为一个文件失败导致整批无反馈。

### 7.3 批量重试

批量重试必须：

- 跳过不允许重试的文件。
- 跳过已有 running task 的文件。
- 保留每个文件的错误原因，重试成功后清理旧错误。
- 支持按阶段过滤重试。

## 8. 前端信息架构

### 8.1 顶层页面

新增或重构导入入口为：

```text
/import
```

页面包含：

- 批次列表
- 新建批次入口
- 最近批次状态摘要
- 可继续批次数
- 失败批次数

### 8.2 批次详情页

```text
/import/batches/{batch_id}
```

布局：

1. 顶部批次摘要
   - 批次名
   - 总文件数
   - 当前运行状态
   - 总进度
   - 最近更新时间

2. 阶段总览
   - 上传
   - MinerU
   - 切题
   - 分类
   - 审核

3. 批量操作栏
   - 全选
   - 继续未完成
   - 暂停选中
   - 重试失败
   - 取消选中
   - 清理失败/已取消

4. 筛选栏
   - 当前阶段
   - 状态
   - 错误类型
   - 文件名搜索

5. 文件表格
   - checkbox
   - 文件名/路径
   - 当前阶段
   - 阶段进度
   - 草稿数
   - 错误摘要
   - 更新时间
   - 单文件操作

### 8.3 不再默认使用大卡片

100 个文件时，大卡片不可用。批次详情应使用紧凑表格。

卡片只适合：

- 批次列表项
- 单个文件详情抽屉
- 错误摘要分组

## 9. 前端状态设计

### 9.1 选择状态

文件表格支持：

- 当前页全选
- 当前筛选结果全选
- 取消选择
- 显示已选择数量

批量操作基于选择集或筛选条件执行。后端必须再次校验，不信任前端选择。

### 9.2 刷新恢复

页面刷新后：

- 批次列表从 `GET /import-batches` 恢复。
- 批次详情从 `GET /import-batches/{id}` 和 `GET /summary` 恢复。
- 文件表格从后端分页查询恢复。
- 不依赖浏览器内存里的 `File` 对象判断导入阶段。

### 9.3 轮询策略

有运行中任务时：

- 批次 summary 每 2-5 秒轮询。
- 文件列表可低频刷新，或仅刷新当前页。
- 用户正在勾选文件时，刷新不得清空选择。

无运行中任务时：

- 停止高频轮询。
- 提供手动刷新。

## 10. 上传工作流

### 10.1 P0 上传流程

1. 用户新建批次。
2. 用户选择文件/文件夹。
3. 前端展示本地待上传清单。
4. 点击“开始上传”。
5. 每个文件上传成功后立即创建后端 File 和 ImportBatchFile。
6. 上传完成后批次进入 `running` 或 `paused`。
7. MinerU 按目标阶段自动运行或由用户批量启动。

### 10.2 P1 上传恢复流程

1. 选择文件后，先把文件元信息注册到批次清单。
2. 上传时逐个补齐文件内容。
3. 刷新后，未上传项仍在批次中显示为 `等待重新选择文件`。
4. 用户重新选择同一文件夹后，前端按路径/大小/hash 匹配并继续。

### 10.3 P2 分片续传

单独设计，不阻塞 P0/P1：

- `upload_sessions`
- `upload_chunks`
- chunk checksum
- merge endpoint
- upload progress per file

## 11. 数据库改动

### 11.1 新增表 `import_batches`

建议字段：

```text
id
tenant_id
user_id
name
status
source
total_files
created_at
updated_at
completed_at
metadata_json
```

### 11.2 新增表 `import_batch_files`

建议字段：

```text
id
batch_id
file_id
original_path
display_order
upload_status
last_action
last_error
created_at
updated_at
```

### 11.3 File 表补充

可选字段：

```text
batch_id
original_path
```

如果通过关系表即可满足查询，`File` 可不直接加 `batch_id`，避免强耦合。

## 12. 实施阶段

### 阶段 1: 后端批次基础

- 新增 `ImportBatch` / `ImportBatchFile` 模型。
- 新增 Alembic 迁移。
- 新增批次 CRUD API。
- 上传接口支持 `batch_id`。
- 文件列表支持按 `batch_id` 查询。
- 测试批次创建、上传关联、列表查询。

### 阶段 2: 批量操作 API

- 实现 `continue_unfinished`。
- 实现批量 retry/pause/cancel。
- 实现逐项返回结果。
- 测试混合状态文件的批量操作。

### 阶段 3: 前端批次工作台

- 新增 `/import` 批次列表。
- 新增 `/import/batches/{id}` 批次详情。
- 用表格替代批量文件卡片。
- 支持多选、筛选、批量操作。
- 支持 summary 轮询。

### 阶段 4: 上传恢复

- 上传前注册批次文件元信息。
- 未上传文件可重新选择后匹配继续。
- 上传失败可批量重试。
- 文件夹导入保留相对路径。

### 阶段 5: 视觉与可用性收尾

- 大批量表格性能优化。
- 错误分组和批量清理。
- 批次详情抽屉。
- 响应式检查。

## 13. 测试计划

### 13.1 后端测试

必须覆盖：

- 创建批次。
- 上传文件并关联批次。
- 查询批次 summary。
- 批量继续未完成。
- 批量取消。
- 批量重试失败项。
- 混合状态下跳过不可操作文件。
- 已完成 MinerU/切题/分类的文件不会重复执行前置阶段。

### 13.2 前端 E2E

必须覆盖：

1. 新建批次并上传多个文件。
2. 批次详情显示总数和阶段统计。
3. 勾选多个文件并批量取消。
4. 筛选失败项并批量重试。
5. 批量继续未完成后，文件进入正确阶段。
6. 刷新页面后批次状态仍保留。
7. 100 条文件列表可扫描、可筛选、可选择。

### 13.3 真实联调

至少用一批真实讲义验证：

- 10 份文件：完整跑通 MinerU -> 切题 -> 分类。
- 100 份文件：验证批量上传、批量取消、批量继续、页面性能。
- 人为中断：关闭页面、重启前端/后端/worker 后继续。
- 外部失败：MinerU 或 LLM 失败时批量重试和错误展示正确。

## 14. 验收标准

P0 验收必须满足：

1. 用户可以创建批次并上传多文件。
2. 用户可以在批次详情里看到所有文件和阶段统计。
3. 用户可以多选文件并批量运行、重试、暂停、取消。
4. 用户可以点击“继续未完成”，系统按每个文件当前状态自动进入正确阶段。
5. 页面刷新或服务重启后，已上传文件状态完整保留。
6. 已完成 MinerU 的文件不会重新 MinerU。
7. 已完成切题的文件不会重新切题。
8. 已完成分类的文件进入审核区。
9. 100 份文件场景下，列表仍可用，不要求逐个卡片操作。
10. 后端状态和前端展示一致。

## 15. 风险

| 风险 | 影响 | 对策 |
| --- | --- | --- |
| 批量操作误伤文件 | 用户取消不该取消的任务 | 操作前显示数量，后端逐项校验，保留结果明细 |
| 任务重复投递 | 浪费 MinerU/LLM 资源 | 后端检查 running task 和已有产物 |
| 上传恢复和文件匹配不准 | 用户重新选择后无法继续 | P0 先支持已上传文件断点续跑，P1 再做路径/大小/hash 匹配 |
| 100 文件前端性能差 | 页面卡顿 | 表格分页/虚拟列表，summary 单独轮询 |
| 旧错误残留 | 用户误判任务失败 | 阶段成功时清理 file-level error |
| 外部服务不稳定 | 批量失败 | 错误分组、批量重试、阶段可恢复 |

## 16. 后续拆任务建议

1. 后端模型与迁移：`import_batches` / `import_batch_files`。
2. 批次 CRUD 与文件关联 API。
3. 批量操作 API：继续、重试、暂停、取消。
4. 批次 summary 聚合查询。
5. 前端 `/import` 批次列表。
6. 前端批次详情表格。
7. 前端批量选择和批量操作。
8. 上传恢复 P1。
9. 真实 100 文件联调和性能优化。

