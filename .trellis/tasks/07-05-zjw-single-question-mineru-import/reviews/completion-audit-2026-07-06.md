# 组卷网导入集成完成性审计 - 2026-07-06

## 1. 审计结论

当前任务没有达到“全部阶段完成”的证明标准。

已证实完成的范围：

- 代码实现已覆盖 URL 导入、浏览器 payload 导入、来源追溯、整卷渲染、File Bridge、每卷一次任务调度、ZJW 专用切题分流、规则切题、草稿构建、审核来源抽屉、发布回写和正式题来源历史。
- 自动化门禁已覆盖 fixture/fake/mock 的完整闭环；WSL Playwright Chromium 已补跑前端导入阶段 E2E。
- 真实站点链路已证实到“列表页采集 -> 详情页解析 -> 整卷 PDF 渲染 -> File/ProcessingTask -> MinerU 阶段失败终态”。

未证实完成的范围：

- 真实 MinerU 输出、真实规则切题、真实草稿、真实审核和真实发布历史闭环未完成。阻断原因是当前运行环境没有 `MINERU_TOKEN`。
- 因 token 缺失发生在外部提交前，本次真实 E2E 的 `actual_calls=0` 是正确结果，不是完整 MinerU 链路通过证据。

## 2. 当前权威证据

| 证据 | 结果 |
|---|---|
| 最新相关提交 | `0ff5ed1 补充组卷网导入 Playwright E2E 证据` |
| 后端 lint | `cd backend && .venv/bin/ruff check app/` 通过 |
| 后端测试 | `cd backend && .venv/bin/python -m pytest tests/`，273 passed |
| 迁移 | `cd backend && .venv/bin/alembic upgrade head` 通过 |
| 前端 lint | `cd frontend && npm run lint` 通过 |
| 前端测试 | `cd frontend && npm test`，11 files / 85 tests passed |
| 前端构建 | `cd frontend && npm run build` 通过 |
| 前端 Playwright E2E | `cd frontend && npm run test:e2e -- tests/e2e/import-stages.spec.ts --project=chromium`，12 passed |
| 真实站点 E2E 报告 | `docs/reports/组卷网真实站点E2E报告-2026-07-06.md` |
| 真实 E2E 批次 | `6f051634-644f-4a74-9116-84557f3e7266` |

真实 E2E 批次结果：

| 指标 | 结果 |
|---|---|
| 输入 | 3 个上海高中数学试卷列表页，`limit_per_page=1`，`delay_ms=5000` |
| 派生详情页 | 3 个 |
| 来源题 | 47 道 |
| 整卷 PDF | 3 个 PDF 均生成 |
| `planned_calls` | 3 |
| `actual_calls` | 0 |
| `reused_calls` | 0 |
| 终态 | `failed`，`failed_paper_count=3`，`running_count=0` |
| 失败原因 | `MINERU_FAILED: MinerU token is not configured` |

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
| 20 题试卷默认 1 File / 1 Task / 每卷一次 MinerU | 已证实于 mock/fixture；真实 MinerU 未证实 | File Bridge 测试、mock MinerU；真实 E2E 证实 3 卷 3 Task，但未实际提交 MinerU |
| 批次预算区分 planned/actual/reused，失败不挂 running | 已证实 | `test_file_bridge_*budget*`、`test_zjw_batch_detail_marks_terminal_failed_task_as_failed`、真实 E2E `actual_calls=0` |
| 纯试卷规则切题生成多道草稿且不调用 LLM | 已证实于 fixture/mock | ZJW split strategy、pipeline bridge、draft builder 测试 |
| 讲义 fixture 进入 LLM 辅助路径 | 已证实 | `test_zjw_handout_split_stage_uses_handout_llm_boundary`、split strategy 测试 |
| 每题 Markdown span、页码/块定位和切题证据 | 已证实于 fixture/mock | `test_persist_rule_split_result_writes_split_run_and_links`、draft link 测试 |
| refresh/pdf hash 复用仍显式定位当前版本 | 已证实 | `test_refresh_reusing_file_keeps_old_zjw_drafts_and_classifies_current_split_run`、ambiguous context 测试 |
| 审核页低密度交互 | 已证实于前端测试；真实草稿未证实 | `ZjwSourceDrawer.test.tsx`、`review-flow.test.tsx` |
| 从 ZJW 草稿稳定获取 `source_question_id` | 已证实 | `zjwSource.test.ts`、review-flow source drawer 测试 |
| 浏览器 payload 完整进入同一链路 | 已证实于 mock | browser payload API 集成测试 |
| payload `questions` 数组为权威来源题列表 | 已证实 | `test_payload_adapter_uses_questions_array_as_authoritative_source`、browser payload API 测试 |
| 发布后从正式题反查 ZJW 来源 | 已证实于测试 | `test_publish_draft_writes_zjw_question_link`、`getQuestionZjwSourceHistory` 前后端测试 |
| refresh 新草稿更新同一正式题并保留历史 link | 已证实于测试 | `test_publish_refresh_draft_updates_existing_question_and_keeps_history`、review-flow 更新已有题测试 |
| 正式题详情展示 ZJW 多版本来源历史 | 已证实于测试 | `question-browser-flow.test.tsx`、questions API/frontend tests |
| 失败题按题重试不影响其他题 | 已证实于 API/mock | `test_question_retry_draft_does_not_create_mineru_task`、frontend API tests |
| 自动化测试不访问真实组卷网站点 | 已证实 | tests 使用 fixtures/fake collector/mock MinerU；真实 E2E 单独人工触发 |
| 真实站点 E2E 最多 3 张、低频并输出报告 | 部分证实 | 已输出报告；真实 MinerU 成功链路未证实 |

## 4. 剩余完成条件

要把任务判定为真正完成，还需要以下强证据：

1. 配置可用 `MINERU_TOKEN`，重启后端和 Celery worker，确认 `E2E_TEST` 未设置。
2. 对真实批次内 3 张卷执行 `retry_from=mineru`，或重新以 `refresh=true` 导入同一 3 个列表页。
3. 观察 `submit_file()` 返回真实 MinerU `batch_id`，批次 `actual_calls=3`，不随 47 道来源题增加。
4. 验证真实 MinerU 产物写入 `ParsedPage` / `OcrBlock` / `full.md`。
5. 验证真实规则切题生成 `zjw_split_runs`、`zjw_question_draft_links` 和多个 `QuestionDraft`。
6. 启动前端或 Playwright，验证审核页能打开真实 ZJW 草稿来源抽屉。
7. 发布至少 1 道真实来源草稿，并验证正式题详情可反查 ZJW 来源历史。

## 5. 当前阻断判断

这是本轮连续目标推进中再次遇到的同一外部阻断：没有 `MINERU_TOKEN`。当前仍可通过审计、文档和自动化门禁增强完成性证据，但无法证明“真实 MinerU 成功 -> 真实草稿 -> 真实审核/发布”闭环。

在下一轮若仍没有 token 或等价真实 MinerU 凭据，且没有新的可推进工作，应按目标阻断规则考虑将目标标记为 blocked。
