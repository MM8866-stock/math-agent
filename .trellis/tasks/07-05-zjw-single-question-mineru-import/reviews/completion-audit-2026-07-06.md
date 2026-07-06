# 组卷网导入集成完成性审计 - 2026-07-06

## 1. 审计结论

当前任务已经达到“全部阶段完成”的证明标准。

已证实完成的范围：

- 代码实现覆盖 URL 导入、浏览器 payload 导入、来源追溯、整卷渲染、File Bridge、每卷一次任务调度、ZJW 专用切题分流、规则切题、草稿构建、审核来源抽屉、发布回写和正式题来源历史。
- 自动化门禁覆盖 fixture/fake/mock 的完整闭环；WSL Playwright Chromium 已补跑前端导入阶段 E2E。
- 真实站点链路已证实到“列表页采集 -> 详情页解析 -> 整卷 PDF 渲染 -> 每卷一次真实 MinerU -> 规则切题 -> 草稿生成 -> 审核来源抽屉 -> 发布 -> 正式题来源历史”。
- 批次成本口径已证实按试卷计费：3 张真实试卷产生 3 次真实 MinerU 调用，没有随 47 道来源题放大。

需要说明的边界：

- 自动化测试仍不得访问真实组卷网页面，也不得默认触发真实 MinerU；真实站点 E2E 是人工触发证据。
- 真实 E2E 中两张卷的规则切题结果为 `partial`，但批次无失败、无 running 任务，并生成了可审核草稿；这属于真实 OCR/页面质量下的可审核结果，不阻断功能闭环。

## 2. 当前权威证据

| 证据 | 结果 |
|---|---|
| 审计前基线提交 | `9549b6e 同步组卷网完成性审计提交证据` |
| 后端 lint | `cd backend && .venv/bin/ruff check app/` 通过 |
| 后端测试 | `cd backend && .venv/bin/python -m pytest tests/`，273 passed |
| 迁移 | `cd backend && .venv/bin/alembic upgrade head` 通过 |
| 前端 lint | `cd frontend && npm run lint` 通过 |
| 前端测试 | `cd frontend && npm test`，11 files / 85 tests passed |
| 前端构建 | `cd frontend && npm run build` 通过 |
| 前端 Playwright E2E | `cd frontend && npm run test:e2e -- tests/e2e/import-stages.spec.ts --project=chromium`，12 passed |
| 真实站点 E2E 报告 | `docs/reports/组卷网真实站点E2E报告-2026-07-06.md` |
| 真实 E2E 批次 | `65a36c50-ee31-419f-94d0-ea063d0e6840` |
| 真实审核页截图 | `/tmp/math-agent-zjw-real-review-drawer.png` |

真实 E2E 批次结果：

| 指标 | 结果 |
|---|---|
| 输入 | 3 个上海高中数学试卷列表页，`limit_per_page=1`，`delay_ms=5000` |
| 派生详情页 | 3 个 |
| 来源题 | 47 道 |
| 整卷 PDF | 3 个 PDF 均生成 |
| `planned_calls` | 3 |
| `actual_calls` | 3 |
| `reused_calls` | 0 |
| `draft_created_count` | 44 |
| `split_warning_count` | 0 |
| `failed_count` | 0 |
| `failed_paper_count` | 0 |
| `running_count` | 0 |
| 终态 | `draft_created` |

真实 MinerU 产物：

| `render_id` | `file_id` | 任务状态 | MinerU 标记 | `ParsedPage` | `OcrBlock` | split | link / draft |
|---|---|---|---|---:|---:|---|---:|
| `bad4686d-2f7d-47b1-8b0f-a5802d2babab` | `08f8681f-d744-45c1-87bc-89a764ae79a6` | `succeeded` | `external_call_started=true`，`mineru_batch_id` 已写入 | 3 | 36 | `succeeded` | 7 / 7 |
| `fd15bded-d177-44c8-a863-a26dbb241d83` | `5796511f-9ff9-493a-abf3-05468d236ac6` | `succeeded` | `external_call_started=true`，`mineru_batch_id` 已写入 | 3 | 30 | `partial` | 20 / 19 |
| `a69a8ba5-a5e5-4026-8079-8e68c65d1d46` | `b25f8171-4391-4f13-8087-9b3c75a16f29` | `succeeded` | `external_call_started=true`，`mineru_batch_id` 已写入 | 2 | 40 | `partial` | 18 / 18 |

真实审核和发布证据：

| 检查项 | 结果 |
|---|---|
| 审核页 | `http://127.0.0.1:18002/review?file_id=08f8681f-d744-45c1-87bc-89a764ae79a6` 可打开真实草稿 |
| 来源抽屉 | `zjw-source-drawer` 可见，包含 `预览`、`元数据`、`切题证据` 标签 |
| 前端控制台 | Playwright 检查 `consoleErrorCount=0` |
| 已发布草稿 | `662764dc-796a-43fc-afea-0d93d05de8cd` |
| 生成正式题 | `1caaf7e9-eba7-4dc6-95b0-617e1086fe01` |
| link 回写 | `zjw_question_draft_links.question_id` 已指向正式题，link 状态 `published` |
| 草稿状态 | `review_status=published`，`content_status=published` |
| 来源历史 | `GET /api/v1/questions/1caaf7e9-eba7-4dc6-95b0-617e1086fe01/zjw-source-history` 返回 1 条来源历史 |

## 3. PRD 验收项审计

| PRD 验收项 | 当前判定 | 证据 |
|---|---|---|
| 输入 1 个详情页 URL 后创建批次并缓存 HTML | 已证实 | `test_url_import_api_skips_duplicate_detail_without_refresh`、真实 E2E 派生详情页链路 |
| 每次 URL/payload 提交形成 `source_type=zjw` 批次 | 已证实 | `test_import_batches_have_source_type`、URL/payload API 测试 |
| 列表页识别详情页并按 `limit_per_page` 限制 | 已证实 | `test_url_import_api_handles_list_discovery_rejected_rows_and_mock_pipeline`、真实 E2E 3 个列表页各发现 1 个详情页 |
| 多行 URL 分别处理详情页、列表页、非法 URL、重复 URL | 已证实 | URL import API 测试、URL input service 测试 |
| 列表页派生详情页能反查父级输入 | 已证实 | URL import API 测试断言 `parent_input_id` |
| 浏览器 payload `source_url` 同一校验并可展示 | 已证实 | browser payload API 测试、ZJW source drawer/API 测试 |
| browser payload 重复/refresh 语义 | 已证实 | `test_browser_payload_duplicate_without_refresh_keeps_batch_evidence_only`、`test_browser_payload_refresh_creates_new_source_version` |
| 非法 URL rejected，访问限制 blocked | 已证实 | `test_url_input_service_rejects_unsupported_and_marks_blocked`、URL rules 测试 |
| 重复详情页默认跳过，不重复创建草稿 | 已证实 | `test_url_import_api_skips_duplicate_detail_without_refresh` |
| refresh 保留新旧证据和版本化路径 | 已证实 | source version、storage path、render hash refresh 测试 |
| 至少 50 道 fixture 来源题解析 | 已证实 | `test_parser_reads_at_least_50_fixture_questions`、fixture inventory 测试 |
| 同卷重复 hash/缺题号不同 `source_order` 可保存 | 已证实 | `test_source_questions_allow_duplicate_external_id_and_hash` |
| 难度映射 `0.85/0.65/0.40` | 已证实 | `test_difficulty_mapping_direction_matches_source_semantics` |
| 20 题试卷默认 1 File / 1 Task / 每卷一次 MinerU | 已证实 | File Bridge 测试、mock MinerU；真实 E2E 3 张试卷产生 3 个 File、3 个 Task、3 次真实 MinerU 调用 |
| 批次预算区分 planned/actual/reused，失败不挂 running | 已证实 | `test_file_bridge_*budget*`、`test_zjw_batch_detail_marks_terminal_failed_task_as_failed`、真实 E2E `planned=3/actual=3/reused=0/running=0` |
| 纯试卷规则切题生成多道草稿且不调用 LLM | 已证实 | ZJW split strategy、pipeline bridge、draft builder 测试；真实 E2E 44 个草稿 |
| 讲义 fixture 进入 LLM 辅助路径 | 已证实 | `test_zjw_handout_split_stage_uses_handout_llm_boundary`、split strategy 测试 |
| 每题 Markdown span、页码/块定位和切题证据 | 已证实 | `test_persist_rule_split_result_writes_split_run_and_links`、draft link 测试；真实审核来源抽屉可打开切题证据 |
| refresh/pdf hash 复用仍显式定位当前版本 | 已证实 | `test_refresh_reusing_file_keeps_old_zjw_drafts_and_classifies_current_split_run`、ambiguous context 测试 |
| 审核页低密度交互 | 已证实 | `ZjwSourceDrawer.test.tsx`、`review-flow.test.tsx`、真实审核页 Playwright 检查 |
| 从 ZJW 草稿稳定获取 `source_question_id` | 已证实 | `zjwSource.test.ts`、review-flow source drawer 测试、真实来源抽屉 |
| 浏览器 payload 完整进入同一链路 | 已证实 | browser payload API 集成测试 |
| payload `questions` 数组为权威来源题列表 | 已证实 | `test_payload_adapter_uses_questions_array_as_authoritative_source`、browser payload API 测试 |
| 发布后从正式题反查 ZJW 来源 | 已证实 | `test_publish_draft_writes_zjw_question_link`、`getQuestionZjwSourceHistory` 前后端测试、真实发布和来源历史接口 |
| refresh 新草稿更新同一正式题并保留历史 link | 已证实 | `test_publish_refresh_draft_updates_existing_question_and_keeps_history`、review-flow 更新已有题测试 |
| 正式题详情展示 ZJW 多版本来源历史 | 已证实 | `question-browser-flow.test.tsx`、questions API/frontend tests、真实来源历史接口 |
| 失败题按题重试不影响其他题 | 已证实 | `test_question_retry_draft_does_not_create_mineru_task`、frontend API tests |
| 自动化测试不访问真实组卷网站点 | 已证实 | tests 使用 fixtures/fake collector/mock MinerU；真实 E2E 单独人工触发 |
| 真实站点 E2E 最多 3 张、低频并输出报告 | 已证实 | 本次 3 张试卷、`delay_ms=5000`、报告已更新 |

## 4. 结论

功能集成闭环已经完成。后续如果要继续提升质量，重点不是补交付缺口，而是基于真实 OCR 的 `partial` 样本继续调优规则切题召回率和草稿质量。
