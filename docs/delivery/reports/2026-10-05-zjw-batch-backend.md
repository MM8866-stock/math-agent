# 组卷网两阶段串行导入：后端交付记录

工作树：`/Users/mac/.codex/worktrees/zjw-serial-import/MathAgent`。没有 commit，没有部署，没有对业务库 questionbank 运行迁移或写入。所有数据库验证通过 tests/conftest.py 的 questionbank_test 生命周期进行。前端改动来自并行实施者，本实施者未改前端。

## 当前结论

后端模型、0038 迁移、两阶段清单持久化、数据库串行推进、终态同步、恢复对账、控制服务及 API 已实现。新增 13 个测试在第 3/4 轮运行中全部通过；第 4 轮为 65 passed / 8 failed，8 个失败均为旧 embedding 测试缺少 split-model 准入 fixture。

**尚不能宣称最终整套回归通过。** 随后的验证遭到另一工作树 question-metadata-analysis 的 pytest 并行重建 questionbank_test schema 干扰，出现 UndefinedTableError；最后两轮结果作废。后续小改动（重复审计保留、旧重试入口保护细化、API retry 断言、全重复清单自动完成断言、旧 embedding fixture 修正）通过 lint，但需要协调独占测试窗口后重新跑数据库回归。

## 文件变更

- `backend/app/models/import_batch.py:24` — 新增执行枚举、执行状态/错误/时间戳及索引。
- `backend/app/models/import_batch_item.py:24` — 新增有序清单模型、状态枚举、版本列、批内顺序唯一约束、单 running 部分唯一索引。
- `backend/app/models/__init__.py:17` — 注册新模型/枚举。
- `backend/alembic/versions/0038_import_batch_items.py:1` — 唯一新增迁移，父版本 0037_model_usage_cost；枚举、批次列、清单表、索引及逆向删除。
- `backend/app/services/imports/submission.py:679` — 清单持久化改为 Paper + ImportBatchItem；零 ImportJob；保留跨批去重、嵌套事务兜底和重复审计；created_item_ids 替代 created_job_ids。
- `backend/app/services/imports/submission.py:791` — 抽出 build_zjw_stage_inputs，供真正开始执行时构造冻结输入。
- `backend/app/services/imports/embedding_snapshot.py:50` — async 包装保留，抽出共享同步实现供同步执行器使用。
- `backend/app/services/imports/batch_execution.py:45` — 批次行锁、running 门、source_order 队列、条件 UPDATE 认领、提交后返回 job id。
- `backend/app/services/imports/batch_execution.py:143` — 终态映射、失败暂停，重复通知/旧 attempt 不重复推进。
- `backend/app/services/imports/batch_execution.py:209` — start/resume/cancel/retry 的权限、幂等、条件更新和审计。
- `backend/app/services/imports/control.py:54` — 清单 initial_import（含已被替代的旧 attempt）禁止通过旧 job retry 接口绕过清单队列；非清单/重处理 job 保持原流程。
- `backend/app/tasks/batch_tasks.py:38` — 推进任务、30 秒对账的服务/任务、孤儿暂停、提交后最佳努力派发、worker_ready 注册。
- `backend/app/tasks/celery_app.py:20` — 注册 batch_tasks 与 30 秒 beat 项；未改 worker 并发配置。
- `backend/app/tasks/discovery_tasks.py:193` — 去掉识别派发与死函数，去重查询改清单；完成且无 discovered 项时自动完成执行状态。
- `backend/app/tasks/parse_tasks.py:23` — run_import_job 返回后同 session 同步清单，commit 后再派发下一项。
- `backend/app/api/imports.py:90` — DTO/响应扩展；批次列表放动态 job 路由前；items 限 200、单独取 current_item、旧批次 job counts 映射；四个控制端点。
- `backend/tests/test_import_batch_items.py:18` — 持久化、新建/重复/重复提交、顺序唯一、restricted 状态存储、零 job、零 created_by_job_id。
- `backend/tests/test_import_batch_execution.py:104` — start 幂等、两线程真实 DB 竞争、部分唯一索引、失败暂停/resume、cancel/retry、恢复/孤儿、旧 API counts、提交后派发、四类终态 wrapper、权限、旧 retry 绕过保护、200 条截断；最终新增 API retry/409 断言。
- `backend/tests/test_discovery_tasks.py:38` — 捕获真正识别 task 并断言零派发，旧 job 预期改为 item；新增正常清单 idle/全重复 completed 验证。
- `backend/tests/test_import_zjw_api.py:22` — 隔离模型准入 fixture，旧测试依赖 legacy 默认值，而当前真实默认已为 region-v1；不修改生产准入。
- `backend/tests/test_import_embedding_snapshot.py:106` — ZJW 测试改为开始执行才冻结、重复只有 item；修正旧 seed 缺 provider_revision_id、提交隔离与 split-model 准入替身。
- `backend/tests/test_zjw_question_mvp.py:237` — 采集先得到 item，advance 后才检查逐题 stage/input，原识别断言保持。

## 规格与代码事实的调整

1. freeze_embedding_binding_snapshot 原本只有 async 实现；抽共享 sync 实现 + 原 async run_sync 包装，未复制另一套配置选择逻辑。
2. `ImportJob` 没有 version 列；初次取消实现误用该列，第 2 轮发现并删除。item/batch 的版本递增仍保留。
3. 旧 job retry 可绕过批次串行，故增加 initial_import 清单保护，旧 attempt 也按 batch_id 检测。独立管理员 reprocess 仍是原有流程，不纳入本次清单调度。
4. broker 派发失败不反转已提交状态，不令已提交控制 API 报失败；依赖数据库 reconcile 恢复。
5. 开始执行时模型配置不可用、输入快照无效或 Paper 缺失，不让 running 批次永久空转：item failed，批次 paused，写可见错误。
6. discovery worker 的旧 dispatch 注入参数保留为忽略参数，以兼容已有测试/调用；实际识别派发函数与调用已删除。
7. **restricted 的现有事实**：collector 只提供整个列表页/HTTP 层的 restriction_reason，没有逐份受限 DiscoveredPaper。保留原“受限计数 + 暂停采集”语义，不虚构详情页 item；新增枚举/持久化测试覆盖 restricted 状态，但本次不新增不存在的逐份受限识别来源。需要逐份 restricted 清单时，应先明确 collector 的数据契约。
8. items 超出 200 时 current_item 独立查询，避免正在处理第 201+ 项时详情丢失当前项。
9. 实施规格中未给 ImportBatchItem discovered_from_url 字段；新执行 job 没有伪造该历史列表页字段，来源仍由 batch input 与 item source_url 保留。
10. 两个既有 API/embedding fixture 已过时：新建默认 region-v1 需要配置，旧模型绑定 schema 也要求 provider_revision_id。只调整测试隔离/seed，不削弱生产模型准入、人工审核或题内 A/B 路径。

## 验证命令与结果（按实际运行顺序）

下列 `$PI_SCRATCH_DIR` 为本会话临时目录。日志未作为交付附件，以免暴露非必要测试内部数据。

### 进程检查

多次单独执行：

```bash
ps aux | grep pytest
```

首次及第 1–4 轮前无其他 pytest。后期检测到另一工作树的 metadata pytest（PID 8101、13734、16316、18405 等）。

**执行失误**：首次 baseline 对照把 ps 与 pytest 串在一条 shell 命令里；ps 已显示 PID 8101，但 shell 继续执行了 baseline pytest。这次违反了“发现并行测试则不启动”的要求。该结果作废；之后改为单独观察 ps。后两轮虽然启动前确认没有 pytest，另一会话仍在运行中启动了测试。没有杀停其他进程，没有修改其他工作树。尝试会话消息通知失败：工具 schema 强制 model 字段，而 send 拒绝该字段。应由主 agent 协调独占窗口并通知另一会话重跑可能受干扰的测试。

### 首轮 lint

```bash
cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && .venv/bin/python -m ruff check app/
```

结果：5 errors。4 条由本次删除代码后遗留的 PIPELINE_LEGACY/pipeline_version import 引起，已删除；剩余 recognition_eval.py:301 E731 为基线已有。

### 测试第 1 轮

```bash
cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && .venv/bin/python -m pytest tests/test_import_batch_items.py tests/test_import_batch_execution.py tests/test_discovery_tasks.py tests/test_import_zjw_api.py -q > "$PI_SCRATCH_DIR/backend-test-1.log" 2>&1; tail -n 65 "$PI_SCRATCH_DIR/backend-test-1.log"
```

结果：11 failed, 25 passed。新增 fixture 的 pipeline 字符串/vision 枚举值错误、Legacy Paper 缺 source_provider，已修正；旧 API fixture 的模型准入假设已隔离。该 shell 因末尾 tail 返回 0，pytest 实际失败以日志为准。

### 测试第 2 轮

```bash
ps aux | grep pytest; cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && .venv/bin/python -m pytest tests/test_import_batch_items.py tests/test_import_batch_execution.py tests/test_discovery_tasks.py tests/test_import_zjw_api.py -q > "$PI_SCRATCH_DIR/backend-test-2.log" 2>&1; tail -n 12 "$PI_SCRATCH_DIR/backend-test-2.log"
```

结果：2 failed, 34 passed。两条均是 cancel 引用不存在的 ImportJob.version，已修复。此轮 ps 没有其他 pytest。

### 扩展检查

```bash
cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && .venv/bin/python -m ruff check app/models/import_batch.py app/models/import_batch_item.py app/models/__init__.py app/services/imports/batch_execution.py app/services/imports/submission.py app/services/imports/embedding_snapshot.py app/services/imports/control.py app/tasks/batch_tasks.py app/tasks/discovery_tasks.py app/tasks/parse_tasks.py app/tasks/celery_app.py app/api/imports.py alembic/versions/0038_import_batch_items.py tests/test_import_batch_items.py tests/test_import_batch_execution.py tests/test_discovery_tasks.py tests/test_import_zjw_api.py tests/test_import_embedding_snapshot.py tests/test_zjw_question_mvp.py
```

结果：4 errors。新 test_import_batch_items.py 的未使用 uuid 已删除；test_zjw_question_mvp.py:94/100/203 的三个 E702 为原有分号语句，未改动。

```bash
cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && .venv/bin/python -m ruff format app/models/import_batch_item.py app/services/imports/batch_execution.py app/tasks/batch_tasks.py alembic/versions/0038_import_batch_items.py tests/test_import_batch_items.py tests/test_import_batch_execution.py
```

结果：6 files reformatted；只格式化新增文件，没有对旧模块整文件刷格式。

### 测试第 3 轮（扩展回归）

```bash
ps aux | grep pytest; cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && .venv/bin/python -m pytest tests/test_import_batch_items.py tests/test_import_batch_execution.py tests/test_discovery_tasks.py tests/test_import_zjw_api.py tests/test_import_embedding_snapshot.py tests/test_import_file_api.py tests/test_import_control_api.py tests/test_import_job_pipeline.py tests/test_zjw_discovery.py tests/test_zjw_question_mvp.py -q > "$PI_SCRATCH_DIR/backend-test-3.log" 2>&1; tail -n 30 "$PI_SCRATCH_DIR/backend-test-3.log"
```

结果：37 failed, 101 passed。新增 13 项全部通过，discovery_tasks、ZJW API、ZJW MVP 全通过。失败集中在旧 embedding seed 缺 provider_revision_id、local upload/控制旧测试准入假设、旧 reconciler 预期与 URL external_id 预期。后续 baseline 对照证实这些原始测试在 1350425 上也失败。本轮 ps 无其他 pytest。

### 基线对照

先将 1350425 的 backend 只读导出到 scratch，使用相同解释器和测试配置；未切换/回滚任何工作树。

首次对照命令（因并行冲突作废）：

```bash
ps aux | grep pytest; cd "$PI_SCRATCH_DIR/baseline/backend" && /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend/.venv/bin/python -m pytest tests/test_import_embedding_snapshot.py tests/test_import_file_api.py tests/test_import_control_api.py tests/test_import_job_pipeline.py tests/test_zjw_discovery.py tests/test_import_zjw_api.py -q > "$PI_SCRATCH_DIR/backend-baseline.log" 2>&1; grep -E '^[0-9]+ failed|^ERROR|^FAILED' "$PI_SCRATCH_DIR/backend-baseline.log" | tail -n 8
```

结果：42 failed, 49 passed，但不采用此轮证据。

独立 ps 确认无其他 pytest 后重新执行：

```bash
cd "$PI_SCRATCH_DIR/baseline/backend" && /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend/.venv/bin/python -m pytest tests/test_import_embedding_snapshot.py tests/test_import_file_api.py tests/test_import_control_api.py tests/test_import_job_pipeline.py tests/test_zjw_discovery.py tests/test_import_zjw_api.py -q > "$PI_SCRATCH_DIR/backend-baseline-2.log" 2>&1; result=$?; tail -n 1 "$PI_SCRATCH_DIR/backend-baseline-2.log"; exit "$result"
```

结果：42 failed, 49 passed，退出 1。基线额外包含尚未隔离 admission 的 5 条 ZJW API 失败。

### 测试第 4 轮

```bash
cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && .venv/bin/python -m pytest tests/test_import_batch_items.py tests/test_import_batch_execution.py tests/test_discovery_tasks.py tests/test_import_zjw_api.py tests/test_import_embedding_snapshot.py tests/test_zjw_question_mvp.py -q > "$PI_SCRATCH_DIR/backend-test-4.log" 2>&1; result=$?; tail -n 12 "$PI_SCRATCH_DIR/backend-test-4.log"; exit "$result"
```

结果：8 failed, 65 passed，退出 1。所有新增测试与 discovery/ZJW API/MVP 通过；8 条旧 local embedding 测试均为 Active question split model is required。随后在该测试模块加入 split 准入替身以聚焦 embedding 行为。

### 后期 lint / format

```bash
cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && .venv/bin/python -m ruff check app/; .venv/bin/python -m ruff check app/models/import_batch.py app/models/import_batch_item.py app/models/__init__.py app/services/imports/batch_execution.py app/services/imports/submission.py app/services/imports/embedding_snapshot.py app/services/imports/control.py app/tasks/batch_tasks.py app/tasks/discovery_tasks.py app/tasks/parse_tasks.py app/tasks/celery_app.py app/api/imports.py alembic/versions/0038_import_batch_items.py tests/test_import_batch_items.py tests/test_import_batch_execution.py tests/test_discovery_tasks.py tests/test_import_zjw_api.py tests/test_import_embedding_snapshot.py; .venv/bin/python -m ruff format --check app/models/import_batch_item.py app/services/imports/batch_execution.py app/tasks/batch_tasks.py alembic/versions/0038_import_batch_items.py tests/test_import_batch_items.py tests/test_import_batch_execution.py; git diff --check -- backend
```

结果：全 app 检查只剩基线 recognition_eval.py:301 E731；所列变更检查 All checks passed；6 files already formatted。该命令最后的 git 路径从 backend 执行范围不正确，已在最终检查中使用 git -C 根目录补跑。

```bash
cd "$PI_SCRATCH_DIR/baseline/backend" && /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend/.venv/bin/python -m ruff check app/
```

结果：同一处 recognition_eval.py:301 E731，证明全 app lint 的剩余错误是基线已有。

### 测试第 5、6 轮（并行 schema 干扰，不能采信）

两轮均在单独执行 ps 确认没有其他 pytest 后启动：

```bash
cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && .venv/bin/python -m pytest tests/test_import_batch_items.py tests/test_import_batch_execution.py tests/test_discovery_tasks.py tests/test_import_zjw_api.py tests/test_import_embedding_snapshot.py tests/test_zjw_question_mvp.py -q > "$PI_SCRATCH_DIR/backend-test-5.log" 2>&1; result=$?; tail -n 9 "$PI_SCRATCH_DIR/backend-test-5.log"; exit "$result"
```

结果：33 failed, 29 passed, 13 errors；运行中另一会话启动 metadata pytest。

```bash
cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && .venv/bin/python -m pytest tests/test_import_batch_items.py tests/test_import_batch_execution.py tests/test_discovery_tasks.py tests/test_import_zjw_api.py tests/test_import_embedding_snapshot.py tests/test_zjw_question_mvp.py -q > "$PI_SCRATCH_DIR/backend-test-6.log" 2>&1; result=$?; tail -n 9 "$PI_SCRATCH_DIR/backend-test-6.log"; exit "$result"
```

结果：31 failed, 19 passed, 26 errors；运行中再次出现 metadata pytest。典型错误为 `relation "model_providers" does not exist`，不是本次迁移缺表。最后不再尝试数据库测试，交由主 agent 协调独占窗口。

### 最终静态检查

```bash
cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && .venv/bin/python -m ruff format tests/test_import_batch_execution.py && .venv/bin/python -m ruff check app/models/import_batch.py app/models/import_batch_item.py app/models/__init__.py app/services/imports/batch_execution.py app/services/imports/submission.py app/services/imports/embedding_snapshot.py app/services/imports/control.py app/tasks/batch_tasks.py app/tasks/discovery_tasks.py app/tasks/parse_tasks.py app/tasks/celery_app.py app/api/imports.py alembic/versions/0038_import_batch_items.py tests/test_import_batch_items.py tests/test_import_batch_execution.py tests/test_discovery_tasks.py tests/test_import_zjw_api.py tests/test_import_embedding_snapshot.py && .venv/bin/python -m ruff format --check app/models/import_batch_item.py app/services/imports/batch_execution.py app/tasks/batch_tasks.py alembic/versions/0038_import_batch_items.py tests/test_import_batch_items.py tests/test_import_batch_execution.py && git -C /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent diff --check -- backend
```

结果：退出 0；1 file reformatted、All checks passed、6 files already formatted；backend diff whitespace 检查通过。

## 未验证 / 需要后续验收

- 最终代码的完整数据库回归（需独占 questionbank_test）；新增 API retry 与全重复自动完成最终断言还没有可靠最终运行结果。
- 新迁移升级已由 fixture 成功跑过；downgrade 未实际执行，未对业务库做迁移。
- 真实网站采集、真实模型 A/B 识别、真实 Celery worker/broker/beat、worker 启动恢复均未连接运行；任务包装、提交后派发和恢复逻辑采用可控替身与真实测试 PostgreSQL 验证。
- 前端完全不在本次职责内，未验收。
- 原仓库其他失败测试未全部修复；不为本次目标修改 local upload 生产逻辑、URL 规则、既有识别器、并发配置或模型重试策略。

## 建议主 agent 接手的唯一收尾动作

先与 question-metadata-analysis 会话协调至少 90 秒独占 questionbank_test 的窗口，再单独检查 ps 并执行本报告第 4 轮命令；不要只因为某一刻 ps 为空就与另一个持续测试会话反复竞争。若旧 embedding fixture 后续暴露更深的历史预期冲突，分开报告，不应改变生产识别逻辑来迎合旧测试。

## 追加：独立评审 7 项缺陷的现状核对与验证

上一实施者会话在运行时被回收、报告丢失，代码与测试留在工作区未提交。本节由第二个实施者会话补写：先逐条核对 7 项 FIX 的落实现状，再补做「测试是否真能失败」的变异验证、聚焦回归与基线对照。**本轮没有改动任何生产代码或测试**——7 项修复已由上一会话全部落实，本轮做的是核对、验证、取舍说明与记录。

### 逐条现状

| FIX | 现状 | 位置 | 覆盖测试 |
|---|---|---|---|
| FIX-1 | 已落实，本轮验证通过 | `backend/app/tasks/parse_tasks.py:29-62` | `test_fix1_late_failed_and_superseded_delivery_never_runs`、`test_fix1_unclaimed_queued_job_rejected_but_reprocess_unaffected`、`test_fix1_historical_failed_job_keeps_original_dispatch` |
| FIX-2 | 已落实，本轮验证通过 | `backend/app/services/imports/deletion.py:708-712` | `test_fix2_deleting_only_job_keeps_manifest` |
| FIX-3 | 已落实（选「对账恢复」方案），本轮验证通过 | `backend/app/tasks/batch_tasks.py:78-86` | `test_fix3_deleted_result_releases_slot_and_pauses` |
| FIX-4 | 已落实，本轮验证通过 | `backend/app/services/imports/batch_execution.py:260-286` | `test_fix4_cancel_releases_batch_before_job_phase` |
| FIX-5 | 已落实，本轮验证通过 | `backend/app/tasks/batch_tasks.py:62-63` | `test_fix5_reconciler_rotates_beyond_fifty_active_batches` |
| FIX-6 | 已落实，本轮验证通过 | `backend/app/api/imports.py:480-490` | `test_fix6_failed_item_beyond_window_is_current` |
| FIX-7 | 已落实（取消第二阶段 + 对账恢复），本轮验证通过 | `backend/app/services/imports/batch_execution.py:289-319`、`backend/app/tasks/batch_tasks.py:92-121` | `test_fix7_cancel_waiting_review_and_recover_interrupted_phase[False/True]` |

**FIX-1 细节**：准入在 `ImportJob` 行锁内判定（`parse_tasks.py:29`）。`manifest_job` = 该 job 是 `initial_import` 且所在批次存在清单项（`:30-39`）；只有「job 状态为 `queued`/`running` 且存在 `batch_id=job.batch_id, job_id=job.id, status='running'` 的 item」才 `admitted`（`:40-50`）。非清单批次（旧批次、`local_upload`、reprocess）不满足 `manifest_job`，无条件执行（`:51`）。`run_import_job` 返回后**无条件**调用 `sync_item_from_job` 并 `commit`（`:52-58`），因此 `_cancel`/`_fail_route`/`_finalize`/`ImportStageSuperseded`/deduplicating 完成等所有返回路径都覆盖到；`should_advance` 为真时才在 commit 之后 `try_advance_batch`（`:59-62`）。
额外核对过区域审核恢复不会被这道门挡住：`region_review_v2.confirm_regions` 在派发前把 job 置回 `queued`（`backend/app/services/imports/region_review_v2.py:296-297`），`backend/app/api/imports.py:629-630` 之后才派发，因此 `job.status in (queued, running)` 成立。

**FIX-3 取舍与理由**：选「对账恢复」而不是「让 `delete_job_result` 拒绝这类删除」。理由：删除一个 `succeeded` job 的结果本身是合法操作（正常收尾后 item 是 `awaiting_review`、并不在 `running`）；真正的不一致是「定稿已提交、worker 死在清单同步之前」这个窗口，在删除入口无法与「worker 正在跑」区分，只能由对账兜底。`_delete_job_results_locked` 对 `queued`/`running` job 已经拒绝删除（`deletion.py:384-388`），保留该行为即可；对账同时覆盖 `job_id IS NULL` 的孤儿项（`batch_tasks.py:72-76`）。

**FIX-5 做法与副作用**：对每个进入扫描窗口的批次显式 `batch.updated_at = now()`（`batch_tasks.py:62-63`），使被扫描但未推进的批次轮转到队尾，窗口内不再被长期占满。副作用：每轮最多 50 行 UPDATE（30 秒一次），增加 WAL 与行版本写入，且 `ImportBatch.version` 每次 +1；`updated_at` 目前只被对账排序与 `idx_import_batches_execution_status` 使用，不参与业务判定，因此不改变对外语义。之所以需要显式 touch：批次行的 `onupdate=func.now()` 只在批次行本身被 UPDATE 时触发，而「item/job 有活动 worker」这一分支不写批次行。

**FIX-7 可达性**：`source='zjw'` 批次允许客户端传 `pipeline_version`（`backend/app/api/imports.py:58,305` → `create_zjw_batch` → `freeze_region_selection`），选中 region/mineru-region 时 job 会进入 `awaiting_region_review`（`backend/app/services/imports/stages/layout.py:667-669`），因此这不是纯防御分支，需要真正结束它。结束语义与 `control.cancel_job` 对 `awaiting_region_review` 的处理一致（`cancel_requested=True` + `status=cancelled` + `finished_at`，`backend/app/services/imports/control.py:40-46`）。

### 变异验证：确认每条测试确实能失败

为证明测试不是「跟着实现写死」，对 7 项修复逐条做回退变异（一次性应用），再跑新增测试文件。变异脚本 `$PI_SCRATCH_DIR/mut/apply.py` 只改工作区文件，跑完按 sha256 还原：

```bash
cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && .venv/bin/python "$PI_SCRATCH_DIR/mut/apply.py" apply
DATABASE_URL_ASYNC="postgresql+asyncpg://postgres:postgres@127.0.0.1:55433/questionbank" \
DATABASE_URL_SYNC="postgresql+psycopg2://postgres:postgres@127.0.0.1:55433/questionbank" \
.venv/bin/python -m pytest tests/test_import_batch_review_fixes.py -q
```

结果：`9 failed, 1 passed`。失败的 9 条正好是 7 项修复各自的断言；唯一通过的 `test_fix1_historical_failed_job_keeps_original_dispatch` 断言非清单批次仍按原流程执行，回退 FIX-1 后本就应该通过，属预期。

还原校验：`sha256sum -c "$PI_SCRATCH_DIR/mut/original.sha256"` → 5 个文件全部 `OK`；`git diff --stat` 与变异前一致。还原后再跑三个新增测试文件：`23 passed`。

### 聚焦回归与基线对照

```bash
cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && \
DATABASE_URL_ASYNC="postgresql+asyncpg://postgres:postgres@127.0.0.1:55433/questionbank" \
DATABASE_URL_SYNC="postgresql+psycopg2://postgres:postgres@127.0.0.1:55433/questionbank" \
.venv/bin/python -m pytest tests/test_import_batch_items.py tests/test_import_batch_execution.py \
tests/test_import_batch_review_fixes.py tests/test_discovery_tasks.py tests/test_import_zjw_api.py \
tests/test_import_embedding_snapshot.py tests/test_zjw_question_mvp.py tests/test_import_file_api.py \
tests/test_import_control_api.py tests/test_import_job_pipeline.py tests/test_mineru_region_api.py -q
```

结果：`29 failed, 218 passed`（63.89s）。三个新增测试文件全部通过。

基线对照：`git archive 1350425 backend` 导出到 scratch，用同一解释器跑 5 个既有失败文件（`test_import_embedding_snapshot.py`、`test_import_file_api.py`、`test_import_control_api.py`、`test_import_job_pipeline.py`、`test_mineru_region_api.py`）：

```bash
cd "$PI_SCRATCH_DIR/baseline/backend" && cp <branch>/backend/.env .env && \
DATABASE_URL_ASYNC="postgresql+asyncpg://postgres:postgres@127.0.0.1:55433/questionbank" \
DATABASE_URL_SYNC="postgresql+psycopg2://postgres:postgres@127.0.0.1:55433/questionbank" \
/Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend/.venv/bin/python -m pytest \
tests/test_import_embedding_snapshot.py tests/test_import_file_api.py tests/test_import_control_api.py \
tests/test_import_job_pipeline.py tests/test_mineru_region_api.py -q
```

结果：`37 failed, 138 passed`；去掉参数化后缀后 30 个不同失败用例。本分支聚焦集合 `29 failed` 去参数化后 23 个，**全部包含在基线集合内，无新增失败**；另有 7 条 embedding 用例由失败变通过（上一会话修正了旧 seed 与 split 准入替身）。参数化用例 ID 内含随机 UUID（构造 PDF 时生成），比对时已按 `[` 截断。

环境差异说明：首次对照（基线目录未带 `.env`）曾出现 `test_import_file_api.py::test_anonymous_upload_is_rejected_without_side_effects` 在基线通过、在本分支失败的差异。原因是 `backend/.env` 不在版本库，而本地 `.env` 里 `AUTH_BYPASS_FOR_TEST=1`，`backend/app/api/dependencies.py:22-37` 会为无令牌请求旁路成管理员身份，于是匿名请求走到识别准入并返回 422 `RECOGNITION_MODEL_UNAVAILABLE`。把同一份 `.env` 拷进基线目录后该用例在基线同样失败；单独把该用例在本分支以 `AUTH_BYPASS_FOR_TEST=0` 运行则通过。结论：环境差异，不是代码回归。

### lint / format

```bash
cd /Users/mac/.codex/worktrees/zjw-serial-import/MathAgent/backend && \
.venv/bin/python -m ruff check app/ && \
.venv/bin/python -m ruff check app/services/imports/deletion.py app/services/imports/batch_execution.py \
  app/tasks/batch_tasks.py app/tasks/parse_tasks.py app/api/imports.py \
  tests/test_import_batch_review_fixes.py tests/test_import_batch_items.py tests/test_import_batch_execution.py && \
.venv/bin/python -m ruff format --check app/services/imports/deletion.py app/services/imports/batch_execution.py \
  app/tasks/batch_tasks.py app/tasks/parse_tasks.py app/api/imports.py tests/test_import_batch_review_fixes.py
```

- `ruff check app/`：仅剩基线已有的 `app/services/imports/recognition_eval.py:301 E731`。
- 本次改动/新增文件的 `ruff check`：`All checks passed!`。
- `ruff format --check`：`app/api/imports.py`、`app/services/imports/deletion.py` 会被重排，但这两个文件在基线 `1350425` 上同样不满足 format（老代码长行），不是本次引入；其余 4 个文件 `already formatted`。按上一会话的决定，不整文件重排旧模块。

### 本轮未验证 / 剩余缺口

- 真实 broker/worker/beat、真实网站采集、真实模型 A/B 识别仍未连接运行；FIX-1/4/5/7 的行为用可控替身 + 真实测试 PostgreSQL 验证。
- 迁移 `downgrade` 仍未实际执行；未对业务库 `questionbank` 运行迁移或写入。
- 前端不在本轮范围（FIX-6 的前端契约由另一实施者完成），未验收。
- 聚焦集合内 29 条失败实例去参数化后为 23 个用例，全部包含在基线集合内，逐文件实际原因（均已用响应探针或日志确认，基线同现）：
  - `test_import_file_api.py`（20 条实例）：本地 `.env` 的 `AUTH_BYPASS_FOR_TEST=1` 旁路 + 默认 region 路线准入，匿名/上传请求返回 422 `RECOGNITION_MODEL_UNAVAILABLE`，而非用例期望的 401/202。
  - `test_import_control_api.py`（2 条）：`SPLIT_MODEL_UNAVAILABLE`（`Active question split model is required`）——旧 seed 未建 active split binding。与 `control.retry_job` 新增的清单保护无关（该测试批次没有任何清单项）。
  - `test_import_embedding_snapshot.py`（3 条）：`AttributeError: '_SuccessfulProviderGateway' object has no attribute 'probe_embedding'`——测试替身与 `model_providers.update_model_provider` 的探针接口脱节，属 provider key 轮换测试的既有漂移。
  - `test_mineru_region_api.py`（2 条）：默认 region 路线准入（`freeze_region_selection(None, None)` 需要绑定/DB；上传返回 422）。
  - `test_import_job_pipeline.py`（1 条）：`test_reconciler_dispatches_queued_and_recoverable_running_jobs` 多派发一条（旧 reconciler 预期与当前扫描结果不一致），基线与本分支同现。
- 未为上述任何一条改动生产逻辑。
