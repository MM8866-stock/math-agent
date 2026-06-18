# 前后端联调测试手册

**适用范围**: 本地开发环境、导入三阶段页面、审核页、文件库、后端 API、Celery Worker。  
**目标**: 验证用户真实路径是否跑通，而不是只确认单元测试或 mock 测试通过。

## 1. 联调原则

1. 真实联调必须同时覆盖前端页面、后端 API、Celery Worker、数据库状态。
2. 涉及导入流程时，不能只看页面按钮是否存在；必须确认任务状态、文件状态、草稿数量和错误信息是否正确落库。
3. 修改前端交互后，必须用浏览器点击验证；修改后端或 worker 后，必须重启对应服务。
4. MinerU 和 LLM 可以真实调用。当前优先目标是确定性能和流程跑通，外部服务失败也要确认系统能正确记录失败状态。
5. 如果用户反馈“页面没变化”或“点击没用”，先怀疑服务进程、浏览器缓存、旧 bundle 或测试路径没覆盖真实点击，不要只重复解释代码。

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

## 5. 基础自动化回归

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

## 6. 文件选择与清空联调

页面：`http://127.0.0.1:3000/import/mineru`

必须手动或浏览器自动化验证：

1. 点击 `选择文件`，能打开系统文件选择器。
2. 选择一个 PDF/DOCX 后，`待上传队列` 从 `0 个文件` 变成 `1 个文件`。
3. `上传待处理` 和 `清空` 从禁用变为可点击。
4. 点击 `清空`，队列回到 `0 个文件`，出现 `当前还没有待上传文件。`
5. 再次选择同一个文件，仍能重新进入队列。
6. 点击 `选择文件夹`，能打开文件夹选择器，且目录下受支持文件能进入队列。

注意：Codex in-app browser 的自动化文件上传能力可能受限。若自动化报 `File uploads are not supported by Codex In-app Browser`，不要据此判断业务失败，应改用 Playwright e2e 或用户手动验证。

## 7. 三阶段真实联调

导入流程拆成三个页面：

- MinerU 解析：`/import/mineru`
- 切题：`/import/split`
- 分类：`/import/classify`

### 7.1 MinerU 阶段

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

外部 MinerU 失败时：

- `parse_status` 应为 `failed`
- `error.code` 应是可解释错误，例如 `MINERU_FAILED`
- 页面显示失败原因，并可重试

### 7.2 切题阶段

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

### 7.3 分类阶段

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

## 8. Celery 队列检查

真实联调前先确认没有历史任务阻塞：

```powershell
Push-Location .\backend
python -m celery -A app.tasks.celery_app inspect active
python -m celery -A app.tasks.celery_app inspect reserved
Pop-Location
```

如果发现历史积压任务影响测试，不要直接删除业务数据。先记录任务和文件 ID，再按测试目标决定是否暂停、取消或清理队列。

## 9. 常见问题排查

### 页面没变化

1. 查 `service-summary.json` 的前端 PID。
2. 查实际前端进程是否和摘要一致。
3. 如果不一致，执行前端硬重启。
4. 清 `.next` 后重启。
5. 浏览器 `Ctrl + F5`。
6. 检查 DOM 是否是新结构。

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

## 10. 提交前检查清单

提交前至少完成：

- [ ] `git status --short` 只包含本次相关文件
- [ ] 前端改动已跑 `npm run lint`
- [ ] 导入页改动已跑 `npm run test:e2e -- tests/e2e/import-stages.spec.ts`
- [ ] 后端任务改动已跑 `pytest .\backend\tests\test_pipeline_stages.py -q`
- [ ] 涉及 worker 改动已重启 Celery
- [ ] 涉及前端点击/上传改动已做浏览器级验证
- [ ] 已确认服务实际 PID 和页面 DOM，不只看脚本输出
- [ ] 每个独立小任务已提交本地 commit

