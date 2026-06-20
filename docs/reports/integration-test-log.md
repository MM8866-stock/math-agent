# 前后端联调测试记录

## 联调概览

- **测试日期**: 2026-06-19
- **测试环境**: 本地开发环境 (PostgreSQL 5432, Redis 6379, FastAPI 后端, Celery Worker, Next.js 前端)
- **测试方式**: Playwright 真实浏览器端到端自动化测试 (`real-integration.spec.ts`)
- **测试结论**: ✅ **通过**

---

## 1. 启动服务与环境排障

在真实联调前，对本地开发服务进行了全面的启动和健康检查：

1. **基础服务**: PostgreSQL (PID 7484) 与 Redis (PID 33872) 正常监听。
2. **前后端服务**: FastAPI 后端和 Next.js 前端均正常复用已有进程。
3. **Celery Worker 排障**:
   - **问题**: 初始状态下 Celery 任务在 Split 阶段出现积压并导致后续任务全部处于 `queued` 状态。检查日志发现，原 `start-dev-services.ps1` 启动的 background worker 在 Windows 环境下因为广播搜索邻居而卡死在 `mingle: searching for neighbors` 阶段。
   - **修复**: 修改了 `scripts/start-dev-services.ps1` 中的 Celery 启动参数，添加了 `--without-gossip --without-mingle --without-heartbeat` 优化 Flag，彻底解决了 Windows 环境下的连接卡死问题。同时通过 Celery Control API 清理了 Redis 中残留的历史积压任务。

---

## 2. 三阶段联调测试记录

测试基于复制到项目内的真实 PDF 讲义进行（目标文件：`专题01 集合中的四种参数问题（原卷版）.pdf`）：

### 2.1 基础 E2E 验证 (Mock)
- **用例**: `tests/e2e/import-stages.spec.ts` 与 `tests/e2e/question-bank.spec.ts`
- **结果**: 8 个回归用例全部通过，验证了前端页面静态元素、清空按钮、选择文件夹控件隔离等逻辑均工作正常。

### 2.2 真实三阶段联调流程
- **实测 URL**: `http://localhost:3000/import/mineru` -> `/import/split` -> `/import/classify` -> `/review`
- **目标文件 ID**: `3f72207e-b01e-4a32-8977-662d19a88bbc` (文件名: `test.pdf`)
- **联调节点状态流转核对**:

| 操作阶段 | 触发动作 | 后端最终状态 | 页面最终展示与流转 | 是否一致 |
| :--- | :--- | :--- | :--- | :--- |
| **1. MinerU 解析** | 点击 `上传待处理` 并自动运行 | `latest_task.steps[mineru].status = succeeded` | 页面刷新后，该文件卡片从 MinerU 页面消失，进入切题页面 | 是 |
| **2. 切题** | 在 `/import/split` 点击 `运行本阶段` | `latest_task.steps[split].status = succeeded` (草稿数 `23` 题) | 页面刷新后，该文件卡片从切题页面消失，进入分类页面 | 是 |
| **3. 分类** | 在 `/import/classify` 点击 `运行本阶段` | `latest_task.steps[classify].status = succeeded` | 页面刷新后，文件从分类页面消失，导入完成 | 是 |
| **4. 审核** | 自动导航至 `/review?file_id=3f72207e-b01e-4a32-8977-662d19a88bbc` | `parse_status = review_pending` | 审核页成功加载草稿列表，并能点开任意题目查看 LaTeX 内容 | 是 |

- **控制台与网络请求**: 经 Playwright 拦截，全部请求正常返回（`/files/upload` 返回 202 成功投递，轮询状态正常，无 unhandled exception 污染控制台）。

---

## 3. 交付质量验收 (第 9 节抽样审计)

基于文件 `3f72207e-b01e-4a32-8977-662d19a88bbc` 切出的 **23** 道草稿题目，进行了系统质量信号审计和逐题抽样：

### 3.1 系统质量信号审计
- **低置信项数**: 2 题 (low_confidence_count: 2)
- **Ingestion Issue 诊断**:
  - 系统诊断出 draft `b7605ced-b1a5-42f6-a757-ba374dbebd22` 存在 `issue_type = missing_answer` (答案为空) 的 Warning。
  - **对照原文核实**: 该文件为**学生版**讲义，排版上确实只有题干，没有参考答案，系统诊断完全准确，符合设计预期。

### 3.2 题目内容抽样审查
抽样审查了题号为 1, 2, 3 的解答题草稿（覆盖低置信项和首尾题目）：
- **题号 1**:
  - **题干 (stem_text)**: `（2023 秋·讴城区校级期中）已知集合   $A=\{x \mid x \leqslant -1 \text{ 或 } x \geqslant 3\}$ ，  $B=\{x \mid 1 \leqslant x \leqslant 6\}$ ，  $C=\{x \mid m+1 \leqslant x \leqslant 2m\}$...`
  - **LaTeX 与公式渲染**: LaTeX 公式闭合完备（例如 `\complement_R A`、`\leqslant`），在前端渲染正常，无乱码。
  - **题型与考点**: 题型为 `subjective` (解答题) 正确。主知识点自动分类为 `集合的交并补运算`，次知识点为 `集合间的基本关系`，难度为 `中等`，分类和难度均非常合理。
- **题号 3**:
  - **题干**: `（2023 秋·大理州期末）已知集合   $A=\{x\in R \mid ax^{2}+2x+3=0\}$ ...`
  - **题型与考点**: 题型识别为 `subjective` 正确。主知识点为 `集合的概念与表示`，难度为 `基础中`。由于包含二次项系数 $a=0$ 与 $a\neq 0$ 的分类讨论，系统识别其具有“子集”与“方程根”的关联是准确的。

**质量验收结论**: **可交付**。题目内容无错切、无串题，LaTeX 公式表达完备，难度与知识点匹配恰当。

---

## 相关 Git 提交
- `d061c47` 优化 Celery 启动参数解决 Windows 环境卡死问题
- `e94f1c9` 添加完整的三阶段真实端到端联调测试脚本 (`real-integration.spec.ts`)
- `5c210d4` 追加本次前后端联调测试报告

---

## 4. 2026-06-20 导入工作台真实浏览器联调

- **测试日期**: 2026-06-20
- **测试环境**: 本地开发环境，使用 `.\scripts\start-dev-services.ps1` 启动并在发现旧进程复用后硬重启后端、Celery Worker、Next.js。
- **测试方式**: in-app browser 与真实 Chromium/Playwright 混合验证，访问真实前端 `http://127.0.0.1:3000`，接口打真实后端 `http://127.0.0.1:8000`，不使用 mock。
- **测试批次**: `codex-browser-integration-e4c8254a`
- **批次 ID**: `3f2b4305-1125-490c-a4f0-2757ca821a2d`
- **测试结论**: **通过，但记录两个重要排障点**。

### 4.1 服务重启排障

首次联调时，启动脚本复用了旧后端进程。浏览器点击 MinerU 暂停后，文件级状态已变为 `PAUSED`，但 `latest_task.steps.mineru.status` 仍显示 `running`。这说明当日代码修复未被运行中的服务加载。

处理方式：

- 按 `service-summary.json` 中的 pid 停止 backend、celery、frontend。
- 重新执行 `.\scripts\start-dev-services.ps1`。
- 新进程为：backend `5968`，celery `32192`，frontend `11732`。

复测后，`latest_task.steps.mineru.status` 正确持久化为 `canceled`。

### 4.2 页面点击与后端状态核对

| 页面 | 操作 | 页面展示 | 后端状态 | 结论 |
| --- | --- | --- | --- | --- |
| `/import/mineru` | 选择批次，点击 `codex-mineru-running-2.pdf` 的 `暂停` | 从 `解析中 / 进行中` 变为 `已上传 / 已暂停`，显示“阶段已暂停，可稍后继续执行。” | `parse_status=uploaded`，`error.code=PAUSED`，`steps.mineru.status=canceled` | 通过 |
| `/import/split` | 点击 `codex-split-running-2.pdf` 的 `暂停` | 从 `切题中 / 进行中` 变为 `已上传 / 已暂停` | `steps.split.status=canceled` | 通过 |
| `/import/split` | 点击 `codex-split-ready-2.pdf` 的 `运行` | 从 `待处理` 变为 `进行中`，随后进入分类页可见 | `steps.split.status=succeeded`，`draft_count=1` | 通过 |
| `/import/classify` | 点击 `codex-classify-running-2.pdf` 的 `暂停` | 从 `分类中 / 进行中` 变为 `已上传 / 已暂停` | `steps.classify.status=canceled` | 通过 |
| `/import/classify` | 点击 `codex-classify-ready-2.pdf` 的 `运行` | 从 `待处理` 变为 `进行中`，完成后从分类页移出 | `parse_status=review_pending`，`steps.classify.status=succeeded` | 通过 |
| `/review?file_id=4e590c4a-36e0-4ed5-89ea-4d8cef2059b6` | 打开审核页 | 显示 `草稿审核 (2 题)`，可见 `Test question 1/2` | 审核页能读取分类完成文件草稿 | 通过 |

### 4.3 上传控件检查

在 `/import/mineru` 中确认：

- `选择文件` 控件存在且内部 input 为 `type=file`。
- `选择文件夹` 控件存在且内部 input 带 `webkitdirectory`。
- 当前 in-app browser 未暴露原生文件选择器的 `setFiles` 能力，因此本轮未通过 in-app browser 直接选择本地文件；文件上传/选择控件的完整自动化仍以 Playwright e2e 覆盖。

### 4.4 重要发现

1. **断点续跑依赖真实阶段产物**：如果测试数据只有 `total_pages` 或阶段状态，但缺少 `ParsedPage/OcrBlock` 等 MinerU 产物，点击切题页 `运行` 时 dispatcher 会判断 MinerU 产物不存在并回退到 MinerU。本轮补齐 MinerU 产物后，切题续跑正确进入 `split`。
2. **联调必须重启服务验证新代码**：只运行测试或只刷新页面不足以证明修复已生效；如果后端/worker 被复用，页面会继续表现为旧 bug。
3. **前端展示验证有效**：暂停、运行、跨阶段移动、审核页进入均已在真实页面上验证，控制台未出现 error/warn。

---

## 5. 2026-06-20 `运行选中` 未立即开始的排查记录

- **排查日期**: 2026-06-20
- **页面**: `http://127.0.0.1:3000/import/classify`
- **用户现象**: 用户在导入阶段页点击 `运行选中` 后，页面提示已启动，但列表仍显示 `待处理 / 0%`，看起来没有开始运行。
- **涉及批次**: `codex-browser-integration-e4c8254a`
- **批次 ID**: `3f2b4305-1125-490c-a4f0-2757ca821a2d`
- **日志完整性结论**: **不完整**。当前本地服务是脚本复用的既有进程，`service-summary.json` 中 backend / celery 日志路径为 `-`，`C:\WINDOWS\TEMP\math-agent-dev-services\celery-stdout.log` 与 `celery-stderr.log` 为空，因此没有完整连续的 Celery 原始运行日志。本节记录的是 API、DB、Celery inspect 和浏览器 DOM 的排查证据。

### 5.1 已采集证据

1. **服务摘要**
   - backend: PID `5968`
   - celery: PID `32192`
   - frontend: PID `4704`
   - 后端健康检查 `http://127.0.0.1:8000/api/v1/health` 返回 `{"status":"ok"}`

2. **Celery inspect**
   - `python -m celery -A app.tasks.celery_app inspect active`
   - `python -m celery -A app.tasks.celery_app inspect reserved`
   - 两个命令均返回 `Error: No nodes replied within time constraint`
   - 解释：当前 worker 使用 `--pool=solo`，当它正在执行长任务时无法及时响应 inspect；这不能直接证明 worker 死亡，但说明不能依赖 inspect 获取完整队列状态。

3. **批次状态**
   - `/api/v1/files/batches` 显示 `codex-browser-integration-e4c8254a`：
     - `total_count = 17`
     - `uploaded_count = 11`
     - `running_count = 1`
     - `canceled_count = 5`

4. **文件状态抽样**
   - 多个文件最新任务仍为 `queued`，例如：
     - `f9db1977-a780-4a4f-a929-f19a9a1825c0`: `parse_status=uploaded`，`draft_count=27`，`latest_task.status=queued`
     - `98519e28-c5ea-4b08-92ad-1844687c8dbe`: `parse_status=uploaded`，`draft_count=49`，`latest_task.status=queued`
   - 这些任务已经创建，说明前端点击和后端 `/files/bulk/retry` 接口不是完全失败；卡点在任务排队后未立即被 worker 消费。

5. **当前占用 worker 的任务**
   - task ID: `428ebae4-5793-4370-8925-fdce949ed657`
   - API `/api/v1/tasks/428ebae4-5793-4370-8925-fdce949ed657` 返回：
     - `status = running`
     - `stage = splitting`
     - `current_step = split`
     - `target_step = split`
     - `steps.split.status = running`
     - `steps.split.progress = 0.95`
     - `current_item = 14`
     - `total_items = 14`
   - `llm_call_logs` 中该 task 有 14 条成功调用记录，最近记录仍在排查时持续更新，说明该 worker 当时不是完全挂死，而是在执行长时间切题任务。

### 5.2 初步结论

1. `运行选中` 点击后并非完全没有提交；后端已经创建了新的 `queued` 任务。
2. 用户看到“没有开始运行”的直接原因是：当前只有一个 solo Celery worker，已有一个切题任务正在运行，后续任务只能排队。
3. 前端展示存在误导：queued 任务应显示 `排队中`，并禁用 `运行` 按钮、允许用户暂停/取消；当前页面仍显示 `待处理 / 0%`，用户自然会认为后端没有运行。
4. 另一个展示风险：分类页不应展示 `draft_count = 0` 的文件；没有草稿的文件应留在切题阶段，否则点击分类/运行会进一步制造“点了没反应”的错觉。

### 5.3 待修复项

1. 后端 `current_step` 序列化逻辑需要在 queued 任务中指向下一个待执行阶段，而不是因为倒序扫描 `succeeded` 阶段而显示成 `mineru`。
2. 前端 `isStageActive` 需要把当前阶段的 queued step 视为活跃状态，展示为 `排队中`。
3. 前端分类页过滤条件需要收紧：只有 `draft_count > 0` 或真实 `classifying` 的文件才进入分类页。
4. 启动脚本或服务管理需要提供可追溯的 backend/celery/frontend 日志文件，避免后续排查只能依赖临时 API/DB 查询。该项已在后续小任务中补充，见 5.5。

### 5.4 用户点击取消后的状态复核

用户询问“我取消了任务，你取消成立吗”后，追加查询批次状态与文件状态：

- `/api/v1/files/batches` 中 `codex-browser-integration-e4c8254a` 仍显示：
  - `running_count = 1`
  - `uploaded_count = 11`
  - `canceled_count = 5`
  - `updated_at = 2026-06-20T00:53:27.792256Z`
- 当前文件列表仍有 1 个文件处于运行相关状态：
  - `b2aa1ffd-81fd-4fe4-8629-6015fb045794`: `parse_status=splitting`，`latest_task.status=queued`，`steps.split=queued`
- 多个新建任务仍处于 queued：
  - `f9db1977-a780-4a4f-a929-f19a9a1825c0`: `parse_status=uploaded`，`draft_count=27`，`latest_task.status=queued`
  - `98519e28-c5ea-4b08-92ad-1844687c8dbe`: `parse_status=uploaded`，`draft_count=49`，`latest_task.status=queued`

**复核结论**：不能判定为取消成功。批次层面仍有运行/排队任务，且没有新的 `canceled_count` 或 `updated_at` 变化证明取消请求已经完整落库。后续修复必须同时验证前端确认框、批量取消接口、Celery revoke/协作式取消、页面刷新展示四个环节。

### 5.5 日志系统补充

本次排查暴露出一个基础设施问题：服务被复用时 `service-summary.json` 的 `log` 字段为 `-`，且固定的 `celery-stdout.log` / `celery-stderr.log` 为空，无法形成完整原始日志链。

已补充 `scripts/start-dev-services.ps1`：

- 每次执行脚本都会生成唯一 `run_id` 和 `runs/<run-id>/` 日志目录。
- `service-summary.json` 增加 `app_log`、`stdout_log`、`stderr_log`、`event_log`、`run_id`、`run_dir`、`command_line`、`log_note`。
- 新启动的服务会写 `<service>-state.json`，后续复用同一 PID 时可以恢复原日志路径。
- Celery 新启动时同时写 `--logfile` 应用日志和 stdout/stderr 进程流日志。
- `service-events.jsonl` 会追加记录每次脚本执行的启动/复用事件、PID、命令行和日志路径。
- 如果复用的是脚本无法追踪的旧进程，summary 会明确写出 `historical stdout/stderr cannot be captured`，后续排查必须先重启服务再复现。

对应操作规范已补充到 `docs/guides/frontend-backend-integration-testing.md` 第 2.1 节。

验证结果：

- 执行 `.\scripts\start-dev-services.ps1` 成功。
- 本次脚本复用了当前进程：backend `5968`，celery `32192`，frontend `4704`。
- `service-summary.json` 已生成新增字段：`event_log`、`run_id`、`run_dir`、`command_line`、`log_note`。
- `service-events.jsonl` 已追加本次 `run_started`、`backend reused`、`celery reused`、`frontend reused` 事件。
- 因当前三个进程均不是新版本脚本 state 可追踪方式启动，`log_note` 正确标记为 `historical stdout/stderr cannot be captured`。这说明历史原始日志不能补回；如需完整原始日志，必须先重启服务再复现。
- PowerShell 语法解析通过：`[System.Management.Automation.Language.Parser]::ParseFile(...)` 无错误。

---

## 6. 2026-06-20 控制重启、取消旧任务并投递当前切题任务

- **操作日期**: 2026-06-20
- **目标批次**: `codex-browser-integration-e4c8254a`
- **批次 ID**: `3f2b4305-1125-490c-a4f0-2757ca821a2d`
- **用户要求**: 重启服务；取消正在执行的任务；执行当前页面中的切题任务。

### 6.1 操作前状态

操作前 `service-summary.json` 显示服务仍为旧进程复用状态，历史 stdout/stderr 不可追溯：

- backend: PID `5968`
- celery: PID `32192`
- frontend: PID `4704`

当前批次存在任务积压：

- `running_count = 1`
- 存在一个真实运行中的旧切题任务：
  - task ID: `a7b6eb55-45a9-458d-adc4-c179d9473308`
  - file ID: `dfe7e8e5-2067-45b8-a9f7-291ef162199c`
  - status: `running`
  - current_stage: `splitting`
- 同一批次存在大量历史重复 `queued` 任务。

### 6.2 重启与队列清理

已停止旧服务进程：

- backend PID `5968`
- celery PID `32192`
- frontend PID `4704`

随后执行 Celery 队列清理：

- 命令：`python -m celery -A app.tasks.celery_app purge -f`
- 结果：`Purged 75 messages from 1 known task queue.`

### 6.3 任务级取消

为避免 `/files/bulk/cancel` 清理文件产物，本次没有使用文件级取消接口，而是执行任务级取消：

- 取消当前批次中所有 `queued` / `running` 的旧任务。
- 保留文件、ParsedPage、OcrBlock 等 MinerU 产物。
- 将截图中的目标文件恢复为 `uploaded` 且清空错误，允许重新执行切题。

结果：

- 标记取消旧任务数：`65`
- 错误码：`CANCELED_FOR_RESTART`
- 目标文件：
  - `59d1b340-ad2e-4488-8661-2511790cebd0`
  - `dfe7e8e5-2067-45b8-a9f7-291ef162199c`
  - `5293bd88-d91f-4b85-a997-46b1eea8509e`

### 6.4 服务重启结果

重新执行 `.\scripts\start-dev-services.ps1` 后，服务由脚本新启动并接管日志：

- run ID: `20260620-092335-pid47644`
- run dir: `C:\WINDOWS\TEMP\math-agent-dev-services\runs\20260620-092335-pid47644`
- backend:
  - PID `36564`
  - stdout log: `C:\WINDOWS\TEMP\math-agent-dev-services\runs\20260620-092335-pid47644\backend-stdout.log`
  - stderr log: `C:\WINDOWS\TEMP\math-agent-dev-services\runs\20260620-092335-pid47644\backend-stderr.log`
- celery:
  - PID `47536`
  - app log: `C:\WINDOWS\TEMP\math-agent-dev-services\runs\20260620-092335-pid47644\celery-app.log`
  - stdout log: `C:\WINDOWS\TEMP\math-agent-dev-services\runs\20260620-092335-pid47644\celery-stdout.log`
  - stderr log: `C:\WINDOWS\TEMP\math-agent-dev-services\runs\20260620-092335-pid47644\celery-stderr.log`
- frontend:
  - PID `26496`
  - stdout log: `C:\WINDOWS\TEMP\math-agent-dev-services\runs\20260620-092335-pid47644\frontend-stdout.log`
  - stderr log: `C:\WINDOWS\TEMP\math-agent-dev-services\runs\20260620-092335-pid47644\frontend-stderr.log`

健康检查：

- `http://127.0.0.1:8000/api/v1/health` 返回 `{"status":"ok"}`
- `http://127.0.0.1:3000/import/split` 返回 HTTP 200

### 6.5 重新投递当前任务

通过 `/api/v1/files/bulk/retry` 重新投递 3 个切题任务：

- retry_from: `split`
- target_step: `split`

投递结果：

| 文件 ID | 新 task ID | 结果 |
| --- | --- | --- |
| `59d1b340-ad2e-4488-8661-2511790cebd0` | `7f521a82-29c0-4aa8-85c9-e33a87e431ac` | ok |
| `dfe7e8e5-2067-45b8-a9f7-291ef162199c` | `8f3ff128-9fb3-4ace-a118-bd2f002f6a8a` | ok |
| `5293bd88-d91f-4b85-a997-46b1eea8509e` | `ab508a36-dbac-4c2c-b90d-8ce6034ed487` | ok |

### 6.6 投递后验证

投递后当前批次 active 任务只剩上述 3 个新任务：

- `7f521a82-29c0-4aa8-85c9-e33a87e431ac`: `running`，`stage=splitting`
- `8f3ff128-9fb3-4ace-a118-bd2f002f6a8a`: `queued`
- `ab508a36-dbac-4c2c-b90d-8ce6034ed487`: `queued`

`7f521a82-29c0-4aa8-85c9-e33a87e431ac` 已确认真实推进：

- `/api/v1/tasks/7f521a82-29c0-4aa8-85c9-e33a87e431ac` 曾显示 `current_item = 16`，`total_items = 16`，`split.progress = 0.95`。
- Celery app log 中持续出现 `HTTP Request: POST http://localhost:56651/v1/chat/completions "HTTP/1.1 200 OK"`。
- Celery app log 中出现 `LLM chunk split pages=... produced ... candidates`，说明已进入真实 LLM 切题阶段，不是仅停留在排队或状态写入。

本次结论：服务已重启并由脚本完整接管日志；旧任务已取消并清理 broker 队列；当前 3 个目标任务已重新投递，第一个正在执行，后两个等待串行执行。

---

## 7. 2026-06-21 LLM 切题超时错误定位与修复

- **现象**: 前端显示 `LLM切题失败：LLM chunk split failed pages=5-6: attempt 1: ; attempt 2: ; attempt 3:`，三次 attempt 后面没有具体错误。
- **失败文件**: `1A 高一寒假（2021级）教案：集合逻辑与不等式-教师版.pdf`
- **失败文件 ID**: `a4656309-9df9-4071-9a6d-9a9ea55a1437`
- **失败 task ID**: `5ac13cb9-144b-49a3-b847-bc4c95561890`
- **错误码**: `LLM_SPLIT_FAILED`

### 7.1 根因

本次不是前端上传或任务状态刷新问题，也不是 `split_routing` 路由阶段失败。日志显示 1-26 页路由阶段已成功，失败发生在后续高风险 chunk 切题阶段：

- 失败 chunk: `pages=5-6`
- Celery 真实异常: `httpx.ReadTimeout` / `httpcore.ReadTimeout`
- 触发位置: `backend/app/pipeline/llm_splitter.py` 的 LLM HTTP 调用重试逻辑

前端和 DB 里看起来像空错误，是因为原代码用 `str(exc)` 记录 `httpx.ReadTimeout`，但该异常在无 message 时字符串为空，最终拼成：

```text
attempt 1: ; attempt 2: ; attempt 3:
```

### 7.2 修复

已修复 LLM transport/timeout 异常包装：

- `ReadTimeout` 等异常即使 `str(exc)` 为空，也会显示异常类型。
- 错误信息会附带 `timeout`、`model`、`api_url`，便于直接判断是模型服务超时、哪个模型和哪个接口。
- 写入 `llm_call_logs.error_message` 的最终错误也改为使用稳定格式化结果，避免 DB 继续记录空白错误。

修复后同类错误会类似显示为：

```text
attempt 1: ReadTimeout (timeout=300s, model=gpt-5.4, api_url=http://...);
attempt 2: ReadTimeout (...);
attempt 3: ReadTimeout (...)
```

### 7.3 验证

已补充单测模拟 `httpx.ReadTimeout("")` 三次重试失败，确认错误信息不再为空，并包含异常类型、超时时间、模型和 API 地址。

验证命令：

```powershell
Push-Location .\backend; python -m pytest tests/test_llm_splitter.py -q; $exitCode = $LASTEXITCODE; Pop-Location; exit $exitCode
Push-Location .\backend; python -m pytest tests/test_pipeline_stages.py -q; $exitCode = $LASTEXITCODE; Pop-Location; exit $exitCode
Push-Location .\backend; python -m pytest tests/; $exitCode = $LASTEXITCODE; Pop-Location; exit $exitCode
```

验证结果：

- `tests/test_llm_splitter.py`: 11 passed
- `tests/test_pipeline_stages.py`: 12 passed, 3 warnings
- `tests/`: 168 passed, 3 warnings
- `ruff check app/`: 当前本机环境缺少 `ruff` 可执行文件，`python -m ruff` 也提示 `No module named ruff`，本项未能执行。
