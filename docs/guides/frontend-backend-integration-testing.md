# 前后端联调测试手册

**适用范围**: 本地开发环境、导入三阶段页面、审核页、文件库、后端 API、Celery Worker。  
**目标**: 验证用户真实路径是否跑通，而不是只确认单元测试或 mock 测试通过。

## 1. 联调原则

1. 真实联调必须同时覆盖前端页面、后端 API、Celery Worker、数据库状态。
2. 前端展示本身是联调对象，不是后端状态的附属结果。后端跑通但页面不刷新、显示错阶段、按钮状态错误，都视为联调失败。
3. 涉及导入流程时，不能只看页面按钮是否存在；必须确认用户可见状态、任务状态、文件状态、草稿数量和错误信息是否一致。
4. 修改前端交互后，必须用浏览器点击验证；修改前端展示逻辑后，必须验证每个状态在页面上的视觉和文案表现。
5. 修改后端或 worker 后，必须重启对应服务，并验证页面能感知后端新状态。
6. MinerU 和 LLM 可以真实调用。当前优先目标是确定性能和流程跑通，外部服务失败也要确认系统能正确记录失败状态并正确展示给用户。
7. 如果用户反馈“页面没变化”或“点击没用”，先怀疑服务进程、浏览器缓存、旧 bundle、前端状态映射或测试路径没覆盖真实展示，不要只重复解释代码。

## 2. 启动服务

默认使用项目统一脚本：

```powershell
.\scripts\start-dev-services.ps1
```

脚本会检查 PostgreSQL、Redis，执行迁移，并启动或复用：

- FastAPI: `http://127.0.0.1:8000/api/v1/health`
- Celery worker
- Next.js: `http://127.0.0.1:3000`

启动后检查：

```powershell
Get-Content -LiteralPath 'C:\WINDOWS\TEMP\math-agent-dev-services\service-summary.json' -Encoding UTF8
Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/v1/health' -Method Get
Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:3000/import/mineru' -TimeoutSec 10 | Select-Object StatusCode,RawContentLength
```

### 2.1 服务日志与事件记录

启动脚本会在 `C:\WINDOWS\TEMP\math-agent-dev-services` 下写入可追溯记录：

- `service-summary.json`：本次启动/复用的服务摘要，包含 `pid`、`command_line`、`run_id`、`run_dir`、`app_log`、`stdout_log`、`stderr_log`、`event_log`、`log_note`。
- `service-events.jsonl`：每次执行脚本的事件流，记录启动、复用、进程 PID、命令行和日志路径。
- `runs\<run-id>\`：本次脚本新启动服务的日志目录。
- `<service>-state.json`：脚本启动过的服务状态；后续复用同一个 PID 时，summary 会恢复原日志路径。

排查任务卡住、取消无效、按钮点击后无变化时，必须先保存这些信息到联调记录：

```powershell
$summaryPath = 'C:\WINDOWS\TEMP\math-agent-dev-services\service-summary.json'
$eventsPath = 'C:\WINDOWS\TEMP\math-agent-dev-services\service-events.jsonl'
Get-Content -LiteralPath $summaryPath -Encoding UTF8
Get-Content -LiteralPath $eventsPath -Encoding UTF8 -Tail 30
```

如果 `service-summary.json` 的 `log_note` 显示 `historical stdout/stderr cannot be captured`，说明当前进程不是脚本可追踪状态启动的，历史 stdout/stderr 无法补回。此时不要继续凭感觉排查；先按第 3 节硬重启相关服务，再复现一次，让脚本生成完整日志。

## 3. 硬重启前端

Next.js dev server 有时会留下旧进程或旧 `.next` 缓存。遇到前端改动“看起来完全没生效”时，必须硬重启。

```powershell
$frontendDir = (Resolve-Path .\frontend).Path
$processes = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -and $_.CommandLine -match [regex]::Escape($frontendDir) }
$processes | ForEach-Object { Stop-Process -Id ([int]$_.ProcessId) -Force }
Start-Sleep -Seconds 2
$nextPath = Resolve-Path .\frontend\.next -ErrorAction SilentlyContinue
if ($nextPath) {
  $resolvedNext = $nextPath.Path
  if ($resolvedNext.StartsWith($frontendDir, [System.StringComparison]::OrdinalIgnoreCase)) {
    Remove-Item -LiteralPath $resolvedNext -Recurse -Force
  }
}
.\scripts\start-dev-services.ps1
```

硬重启后再次检查前端相关进程：

```powershell
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -and $_.CommandLine -match [regex]::Escape((Resolve-Path .\frontend).Path) } |
  Select-Object ProcessId,CommandLine |
  Format-List
```

用户浏览器也要强刷新：`Ctrl + F5`，或者关闭当前标签页后重新打开。

## 4. 确认页面加载的是新代码

不能只凭“服务已重启”判断。需要从浏览器 DOM 或页面行为确认。

对导入页文件选择控件，当前正确结构应满足：

- `选择文件` 控件内部包含真实 `<input type="file">`
- `选择文件夹` 控件内部包含真实 `<input type="file" webkitdirectory>`
- `file-input` class 包含 `absolute inset-0 h-full w-full cursor-pointer opacity-0`
- `folder-input` 带 `webkitdirectory`

可以用浏览器自动化或 DevTools 检查 DOM。若看到旧结构，例如按钮通过 JS 调用隐藏 input 的 `click()`，说明页面还在旧 bundle。

## 5. 前端展示环境验收

前后端联调不能停留在“点击按钮后后端状态变了”。每个用户路径都必须回答一个问题：**用户眼前看到的页面，是否足以让他判断系统正在正常工作？**

### 5.1 展示验收范围

至少覆盖：

1. 页面加载状态：是否出现 `正在加载阶段文件...`，加载完成后是否消失。
2. 空状态：当前阶段无文件时是否显示明确文案，而不是空白页面。
3. 列表状态：文件名、文件 ID、草稿数、低置信数是否和 API 一致。
4. 操作状态：点击后按钮是否立即进入 `启动中` / `上传中` / `暂停中` / `取消中`。
5. 运行状态：进度条、阶段文案、按钮禁用状态是否随任务变化。
6. 成功状态：文件是否从当前阶段消失，并出现在下一阶段或审核区。
7. 失败状态：错误文案是否可见、可理解，并保留重试入口。
8. 取消/暂停状态：页面是否显示暂停或取消后的真实结果，而不是残留运行态。
9. 控制台状态：没有新的 `error` / 关键 `warn`。
10. 网络状态：关键 API 没有 4xx/5xx 或 pending 卡死。

### 5.2 后端状态到页面展示的映射

联调时必须逐项核对：

| 后端状态 | 页面应展示 | 按钮应展示 | 位置应变化 |
| --- | --- | --- | --- |
| `uploaded` 且无 MinerU 产物 | MinerU 页待处理 | `运行本阶段` / 可取消 | 留在 MinerU 页 |
| MinerU `running` | MinerU 页进行中、进度增加 | 运行按钮禁用、暂停可用 | 留在 MinerU 页 |
| MinerU `succeeded` 且 `total_pages > 0` | MinerU 页不再显示该文件 | 切题页显示 `运行本阶段` | MinerU -> 切题 |
| Split `running` | 切题页进行中、进度增加 | 运行按钮禁用、暂停可用 | 留在切题页 |
| Split `succeeded` 且 `draft_count > 0` | 切题页不再显示该文件 | 分类页显示 `运行本阶段` | 切题 -> 分类 |
| Classify `running` | 分类页进行中、进度增加 | 运行按钮禁用、暂停可用 | 留在分类页 |
| Classify `succeeded` 且 `review_pending` | 导入三阶段不再显示该文件 | 审核区可见 | 分类 -> 审核 |
| 阶段 `failed` | 当前阶段显示失败 badge 和错误信息 | `重试本阶段` 可用 | 留在可恢复阶段 |
| `CANCELED` | 导入阶段不再出现，或显示明确取消结果 | 不应继续显示运行态 | 不误导用户 |

如果后端状态正确但页面映射不符合这张表，联调结论应写为失败。

### 5.3 页面可见性检查流程

每次触发阶段任务后，按这个顺序检查：

1. 操作前截图或 DOM 摘要：记录当前 URL、目标文件卡片、按钮状态、进度、错误文案。
2. 点击按钮后 1-2 秒内：确认按钮进入临时状态，例如 `启动中`，并且没有重复提交入口。
3. 任务运行中：确认页面显示 `进行中`，进度条随 API 变化，暂停按钮只在运行时可用。
4. 任务完成后：刷新或等待自动刷新，确认卡片移动到正确页面。
5. 查看控制台日志：确认没有新的前端运行时错误。
6. 查看网络请求：确认 `/api/v1/files`、`/api/v1/tasks` 或相关接口返回正常。

联调记录里至少写明：

- 实测 URL
- 目标文件 ID
- 操作前页面状态
- 操作后页面状态
- 后端最终状态
- 页面最终展示是否一致
- 控制台或网络是否有异常

**记录归档位置（强制）**：联调记录不要只留在会话或终端里，必须落库到 `docs/reports/` 下的联调记录文件（如 `docs/reports/integration-test-log.md`，没有就新建并在 `docs/reports/` 索引里登记）。每次真实联调至少追加一条，包含上面字段加测试日期和结论（通过 / 失败 / 部分通过）。否则换会话或换 agent 后记录全部丢失，无法证明交付质量。

### 5.4 展示环境专项测试

导入页至少要测这些展示场景：

1. MinerU 页：队列为空、选择文件后队列非空、清空后恢复空状态、已有失败文件展示错误。
2. MinerU 成功后：文件从 MinerU 页消失，切题页出现同一文件。
3. 切题进行中：切题页显示进度、按钮状态不允许重复运行。
4. 切题成功后：文件从切题页消失，分类页显示草稿数量。
5. 分类成功后：文件从分类页消失，审核区能看到。
6. 任一阶段失败：错误文字显示在对应卡片上，`重试本阶段` 可点击。
7. 浏览器强刷新后：页面仍能根据后端状态恢复正确展示，而不是依赖前端内存状态。

审核页至少要测：

1. 从分类完成文件进入审核区后，审核页能加载草稿。
2. 草稿列表、选中题目、题干/答案/解析区域可见。
3. 图片、公式、Markdown 渲染不遮挡正文。
4. 发布或取消操作后，页面状态和后端状态一致。

文件库至少要测：

1. `review_pending`、`published`、`failed`、`canceled` 等状态筛选显示正确。
2. 搜索/刷新后状态不回退。
3. 错误文件显示错误原因，不把失败伪装成待处理。

### 5.5 视觉和响应式检查

关键页面至少用桌面视口检查一次，必要时加移动视口：

- 桌面：1280 x 720 或当前用户窗口大小
- 窄屏：390 x 844

检查重点：

1. 文字不互相遮挡，长文件名不会挤坏按钮。
2. 进度条、错误文案、按钮在卡片内位置稳定。
3. 按钮禁用态和可点击态有明显差异。
4. 错误文案醒目但不覆盖其他信息。
5. 页面刷新后不会出现空白、无限 loading 或旧错误残留。

### 5.6 前端展示失败的判定

以下情况即使后端正常，也应判为联调失败：

- 后端任务 running，但页面一直显示待处理。
- 后端已 succeeded，但页面仍显示失败或旧错误。
- 文件已进入下一阶段，但仍在上一阶段页面显示。
- 进度条停在旧值，不随任务状态更新。
- 按钮可重复点击导致重复提交。
- 控制台持续出现运行时错误。
- 用户必须手动查后端才知道任务已经完成。

## 6. 基础自动化回归

前端导入阶段页：

```powershell
Push-Location .\frontend
npm run lint
npm run test:e2e -- tests/e2e/import-stages.spec.ts
Pop-Location
```

后端导入阶段任务：

```powershell
pytest .\backend\tests\test_pipeline_stages.py -q
```

这两组通过只能证明基础回归正常，不能替代真实联调。

## 7. 文件选择与清空联调

页面：`http://127.0.0.1:3000/import/mineru`

必须手动或浏览器自动化验证：

1. 点击 `选择文件`，能打开系统文件选择器。
2. 选择一个 PDF/DOCX 后，`待上传队列` 从 `0 个文件` 变成 `1 个文件`。
3. `上传待处理` 和 `清空` 从禁用变为可点击。
4. 点击 `清空`，队列回到 `0 个文件`，出现 `当前还没有待上传文件。`
5. 再次选择同一个文件，仍能重新进入队列。
6. 点击 `选择文件夹`，能打开文件夹选择器，且目录下受支持文件能进入队列。

注意：Codex in-app browser 的自动化文件上传能力可能受限。若自动化报 `File uploads are not supported by Codex In-app Browser`，不要据此判断业务失败，应改用 Playwright e2e 或用户手动验证。

## 8. 三阶段真实联调

导入流程拆成三个页面：

- MinerU 解析：`/import/mineru`
- 切题：`/import/split`
- 分类：`/import/classify`

### 8.1 MinerU 阶段

用户路径：

1. 进入 `/import/mineru`
2. 上传或选择一个待 MinerU 的文件
3. 点击 `上传待处理` 或对已有失败项点击 `运行本阶段` / `重试本阶段`
4. 轮询文件状态

后端检查：

```powershell
$fileId = '<file_id>'
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/files/$fileId" -Method Get | ConvertTo-Json -Depth 8
```

成功标准：

- `latest_task.steps[mineru].status` 为 `succeeded`
- `latest_task.steps[mineru].progress` 为 `1.0`
- `file.total_pages` 有值
- `parse_status` 停在 `uploaded`，不自动进入切题
- 文件从 MinerU 页消失，出现在切题页
- 页面没有残留旧错误信息
- 切题页显示的文件名、文件 ID、页数/草稿数和 API 一致

外部 MinerU 失败时：

- `parse_status` 应为 `failed`
- `error.code` 应是可解释错误，例如 `MINERU_FAILED`
- 页面显示失败原因，并可重试
- 页面不应显示“进行中”或禁用重试按钮

### 8.2 切题阶段

用户路径：

1. 进入 `/import/split`
2. 找到已有 MinerU 产物但草稿数为 0 的文件
3. 点击 `运行本阶段` 或 `重试本阶段`
4. 等待 LLM 切题完成

轮询示例：

```powershell
$fileId = '<file_id>'
for ($i=0; $i -lt 180; $i++) {
  $file = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/files/$fileId" -Method Get
  $task = $file.latest_task
  $split = $task.steps | Where-Object { $_.step -eq 'split' }
  [pscustomobject]@{
    t = (Get-Date).ToString('HH:mm:ss')
    file_status = $file.parse_status
    task_status = $task.status
    split_status = $split.status
    split_progress = $split.progress
    drafts = $file.draft_count
    error = if ($file.error) { $file.error.message } else { $null }
  } | ConvertTo-Json -Compress
  if ($task.status -in @('succeeded','failed','canceled') -and $split.status -in @('succeeded','failed','canceled')) { break }
  Start-Sleep -Seconds 5
}
```

成功标准：

- `latest_task.steps[split].status` 为 `succeeded`
- `latest_task.steps[split].progress` 为 `1.0`
- `draft_count > 0`
- 文件从切题页消失，出现在分类页
- 不自动进入审核
- 分类页显示的草稿数和 API `draft_count` 一致
- 切题页刷新后不再显示该文件

### 8.3 分类阶段

用户路径：

1. 进入 `/import/classify`
2. 找到已有草稿但还未审核的文件
3. 点击 `运行本阶段`
4. 等待分类完成

轮询示例：

```powershell
$fileId = '<file_id>'
for ($i=0; $i -lt 120; $i++) {
  $file = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/files/$fileId" -Method Get
  $task = $file.latest_task
  $classify = $task.steps | Where-Object { $_.step -eq 'classify' }
  [pscustomobject]@{
    t = (Get-Date).ToString('HH:mm:ss')
    file_status = $file.parse_status
    task_status = $task.status
    classify_status = $classify.status
    classify_progress = $classify.progress
    drafts = $file.draft_count
    error = if ($file.error) { $file.error.message } else { $null }
  } | ConvertTo-Json -Compress
  if ($task.status -in @('succeeded','failed','canceled') -and $classify.status -in @('succeeded','failed','canceled')) { break }
  Start-Sleep -Seconds 5
}
```

成功标准：

- `latest_task.steps[classify].status` 为 `succeeded`
- `latest_task.steps[classify].progress` 为 `1.0`
- `parse_status` 为 `review_pending`
- 文件级 `error` 被清空
- 文件从导入三阶段消失，进入审核区
- 审核区能打开该文件的草稿列表
- 导入页刷新后不应再次出现该文件

## 9. 交付质量验收（最重要，且最容易被漏掉）

前面 1-8 节验证的是**管道在流动**：状态会流转、页面会刷新、按钮会变。但用户真正交付的是**题库内容**，不是流程。`draft_count > 0` 只证明切出了东西，不证明切对了。以下情况会让 1-8 节全绿，却交付失败：

- 一道题被切成两道，或两道题被合并成一道（串题 / 漏题）。
- 题干完整但答案张冠李戴（A 题的答案绑到 B 题）。
- 公式渲染成乱码、图片丢失或绑错题。
- 选择题选项缺失或顺序错乱。
- 分类把代数题判成几何题，难度明显不合理。
- 跨页题目只切到前半页。

**判定原则**：交付质量验收不看 `draft_count` 这种计数，只看**抽样出来的具体题目内容对不对**。任何一条质量验收不做，本次联调结论不能写“通过”，最多写“流程通过，内容未验收”。

### 9.1 内容质量必检项（逐题抽样）

每个真实文件，按 `draft_count` 抽样：少于 20 题全检，20-100 题抽 20%（且不少于 10 题），超过 100 题抽至少 20 题且覆盖首尾。抽样必须包含低置信项。

逐题核对（对照原始 PDF/DOCX 的同一道题）：

| 维度 | 检查内容 | 对应字段 |
| --- | --- | --- |
| 题干完整 | 题干无截断、无串入上/下一题内容 | `stem_text` |
| 边界正确 | 一道题不被切成多道，多道不被并成一道 | `question_no` 连续性、相邻 draft |
| 题型正确 | 选择/填空/解答/证明判定与原题一致 | `question_type` |
| 选项齐全 | 选择题选项数量、字母、内容正确 | `options_json` |
| 答案对应 | 答案确实属于这道题，不是隔壁题的 | `answer_text` |
| 解析对应 | 解析与题目匹配，无错位 | `solution_text` |
| 公式正确 | 公式渲染正确，不是乱码或丢失 | `formulas`、`raw_markdown` |
| 图片正确 | 图片存在且绑到正确题目 | `figures` |
| 来源可追 | 来源页码与原文一致，跨页题完整 | `source_pages` |

抽样取 draft 详情：

```powershell
$draftId = '<draft_id>'
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/question-drafts/$draftId" -Method Get | ConvertTo-Json -Depth 8
```

按文件列出所有 draft 概要（用于核对题号连续性、题型分布）：

```powershell
$fileId = '<file_id>'
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/question-drafts?file_id=$fileId&page_size=100" -Method Get |
  Select-Object -ExpandProperty items |
  Select-Object question_no, question_type, content_status, confidence, binding_status |
  Format-Table
```

### 9.2 利用系统已有的质量信号（先看机器判定，再人工抽样）

后端在切题阶段已经跑了内容质量检查，结果落在 `ingestion-issues` 和每个 draft 的状态字段上。不要绕过它们重新发明检查，先把这些信号读出来，定位“系统自己都觉得有问题”的题，优先人工核对：

```powershell
$draftId = '<draft_id>'
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/question-drafts/$draftId/ingestion-issues" -Method Get |
  Select-Object stage, issue_type, severity, message | Format-Table
```

需要重点关注的信号：

- `content_status = needs_review`：系统已判定该题内容有问题（空题干、题型未识别、选项不足等），必须人工核对。
- `binding_status = low_confidence` 或 `failed`：题目与 OCR 块绑定不可靠，常见于公式题、跨页题。
- `confidence < 0.65`：解析置信度偏低。
- issue 里出现 `empty_stem` / `short_stem` / `unknown_question_type` / `choice_options_missing` / `missing_answer` / `multi_page_question`：逐条对照原文确认。

验收要求：**所有 `severity = error` 的 issue 必须在审核区可见且能被处理；不能出现机器判定有问题、但页面把它当正常待审题展示。** 这是第 9 节和第 5 节的交叉点——质量问题也必须在前端如实暴露。

### 9.3 分类与难度验收

分类阶段成功（`classify.status = succeeded`）不等于分类正确。抽样核对：

1. `primary_topic_id` 对应的知识点与题目实际考点一致（不是张冠李戴）。
2. `knowledge_points` 不为空且合理。
3. `difficulty` / `difficulty_label` 与题目实际难度大致相符，没有明显离谱（简单计算题被判最高难度）。
4. `classification_status = failed` 的题，`classification_error` 有可解释原因，且审核页能看到。

```powershell
$fileId = '<file_id>'
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/question-drafts?file_id=$fileId&page_size=100" -Method Get |
  Select-Object -ExpandProperty items |
  Select-Object question_no, primary_topic_id, difficulty, difficulty_label, classification_status, classification_confidence |
  Format-Table
```

### 9.4 交付门槛（满足才算“可交付”）

一个文件走完三阶段后，只有同时满足以下条件，本次联调才能写“可交付”：

1. 抽样题目的题干、边界、题型、答案、解析、公式、图片全部正确（9.1）。
2. 所有 `error` 级 ingestion issue 已在审核区暴露，没有被伪装成正常题（9.2）。
3. 分类与难度抽样核对无明显错误（9.3）。
4. 题号连续，无凭空多出或丢失的题（核对总题数与原文）。
5. 审核员仅凭审核页就能完成审核，不需要回去翻原始 PDF 才能发现错切。

任一条不满足，结论写“流程通过，内容不可交付”，并在联调记录里列出具体错题的 `draft_id` 和问题类型。

## 10. Celery 队列检查

真实联调前先确认没有历史任务阻塞：

```powershell
Push-Location .\backend
python -m celery -A app.tasks.celery_app inspect active
python -m celery -A app.tasks.celery_app inspect reserved
Pop-Location
```

如果发现历史积压任务影响测试，不要直接删除业务数据。先记录任务和文件 ID，再按测试目标决定是否暂停、取消或清理队列。

## 11. 常见问题排查

### 页面没变化

1. 查 `service-summary.json` 的前端 PID。
2. 查实际前端进程是否和摘要一致。
3. 如果不一致，执行前端硬重启。
4. 清 `.next` 后重启。
5. 浏览器 `Ctrl + F5`。
6. 检查 DOM 是否是新结构。
7. 检查前端页面可见状态是否和 API 状态一致，不要只看 HTML 是否返回 200。

### 点击选择文件没反应

1. 确认页面 DOM 里可见按钮内部是否包含真实 `input[type=file]`。
2. 确认 input 没有 `disabled`。
3. 确认控件没有被其他元素遮挡。
4. 用 Playwright e2e 验证 `page.waitForEvent('filechooser')`。
5. 如果只有 Codex in-app browser 自动化失败，检查是否是该浏览器不支持自动化上传。

### 清空没反应

1. 先确认队列是否真的大于 0。队列为 0 时清空按钮禁用是正常的。
2. 点击清空后应同时满足：
   - `pendingFiles` 为空
   - 普通文件 input 的 `value` 被清空
   - 文件夹 input 的 `value` 被清空
3. 再选同一个文件必须重新触发入队。

### 任务一直卡住

1. 查 Celery active/reserved。
2. 查后端日志和 Celery 日志。
3. 查文件的 `latest_task`。
4. 若是外部 MinerU/LLM 失败，确认错误是否落库并展示到页面。

### 后端正常但用户看不出来

1. 对比 API 返回的 `parse_status`、`latest_task.steps` 和页面 badge。
2. 检查前端过滤逻辑是否把文件放错阶段页面。
3. 检查页面轮询或刷新逻辑是否停止。
4. 检查错误状态是否未清理，导致成功文件仍显示旧失败文案。
5. 检查按钮是否仍处于 `启动中` / `上传中` 等临时状态。
6. 检查控制台是否有渲染错误导致局部组件未更新。

## 12. 提交前检查清单

提交前至少完成：

- [ ] `git status --short` 只包含本次相关文件
- [ ] 前端改动已跑 `npm run lint`
- [ ] 导入页改动已跑 `npm run test:e2e -- tests/e2e/import-stages.spec.ts`
- [ ] 后端任务改动已跑 `pytest .\backend\tests\test_pipeline_stages.py -q`
- [ ] 涉及 worker 改动已重启 Celery
- [ ] 涉及前端点击/上传改动已做浏览器级验证
- [ ] 涉及前端展示改动已验证页面可见状态和 API 状态一致
- [ ] 已检查控制台错误和关键网络请求
- [ ] 已验证成功、失败、运行中至少一种页面状态
- [ ] 已确认服务实际 PID 和页面 DOM，不只看脚本输出
- [ ] 涉及切题/分类/解析逻辑改动，已按第 9 节做交付质量抽样（不能只看 `draft_count`）
- [ ] 本次联调记录已追加到 `docs/reports/` 下的联调记录文件
- [ ] 每个独立小任务已提交本地 commit
