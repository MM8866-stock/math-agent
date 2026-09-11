# 模型服务中心：LLM 纳管、正式切题与安全沙盒 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for an approved large Goal, or superpowers:executing-plans for inline execution.

**Goal:** 交付 analyzer/auditor 配置纳管、显式可选的正式 LLM 切题和安全沙盒，默认规则切题不变。

**Architecture:** 复用 A 计划的用途控制、准入、网关、预算和审计；LLM 参数与主备 revision 在绑定/批次/任务边界冻结。正式 splitting 按显式策略分派，共用来源校验和候选构建，LLM 成功后进入原向量与人工审核链路；沙盒只使用内存单窗口，不触发业务写入。

**Tech Stack:** FastAPI、Pydantic、SQLAlchemy、Redis Pub/Sub、现有 sync/async LLM 客户端、Next.js、KaTeX、DOMPurify、Vitest、Playwright。

**Approved Spec:** [`docs/superpowers/specs/2026-09-07-model-service-hub-redesign.md`](../specs/2026-09-07-model-service-hub-redesign.md)，第四版 §3.3 正式切题方向已获用户确认，安全底座基线为 `ddc1e67`。

**Status:** 已批准并恢复。A10、B1–B7 已验证，下一批 B8。按用户要求不使用子 Agent，由主 Agent 串行实施、直接复核和验证。逐 Task 状态、提交与验证证据以 [实施总览](2026-09-07-model-service-hub-execution-overview.md) 为准；正式LLM路径已验证后端回归，UI/联合验收仍待B8/B9，部署开关保持关闭。迁移因A5补充0030而顺延：B1实际0031、B6实际0032、B7实际0033，下面早期迁移文件编号按此映射执行。

## Global Constraints

- 前置：[底座计划](2026-09-07-model-service-hub-foundation.md) A1–A10 完成，特别是准入、网关、限额和元数据不能留到 LLM 上线之后。
- 执行环境、测试隔离、提交与用户改动保护沿用 A 计划；全部路径相对仓库根目录。每批一个提交，RED/GREEN 预期不是已执行事实。
- 代码事实：`backend/app/services/imports/stages/split.py` 当前调用规则 splitter；`route.py` 是规则审核/去重。用户已确认新增 `split_strategy=rule|llm`：默认 rule、仅管理员显式授权 llm、失败不切换策略；LLM 结果首版强制人工确认，不引入自动 LLM 审核决策。
- 原始基线 `backend/app/llm/client.py` 的 auditor 403 重试特例已由 B2 移除，后续测试不能恢复该旧行为。`llm_call_logs` 已删除，不使用其历史类型作事实源。
- MinerU 只读；外部 OCR 任务 ID 不可跨端点轮询。前端图表/操作不得假装已经具备自动 LLM 审核业务。

## 与底座衔接的并行执行闸门

- B1 的前置是 A1–A10 的完整集成基线，不把“底座分支已写完”视为可启动条件。尤其必须已验证用途准入、安全网关、预算、审计、引用、发布和 E2E 隔离，才可冻结 LLM 绑定与导入快照。
- B1 → B2 → B3 是 LLM 后端契约主线：绑定/快照先冻结，再接入单一执行器，最后提供来源校验沙盒。三者共享 `model_hub.py`、LLM contracts 和安全预算语义，不并行写入。
- B1–B3 GREEN 且 HTTP/DTO 契约冻结后，B4（用途矩阵与 LLM 沙盒前端）和 B5（正式导入策略与批次快照后端）可在独立 worktree 并行。B4 的前端拥有者不得修改 B5 的导入 API；若两者都需扩展共享 DTO，由接口集成人先合并加法字段并运行两边的 focused tests。
- B6 依赖 B5，B7 依赖 B3、B5、B6 与 A3，B8 依赖 B4–B7，B9 依赖 B1–B8。因此 B6 → B7 → B8 → B9 保持串行；不得为了并行让正式 LLM 路线回退到 rule，或让未完成来源校验的候选进入导入链路。
- 并行数据库测试沿 A 计划的专用库规则执行；在未提供独立、白名单测试库前，LLM 轨道只可并行编写或执行无状态前端测试，迁移/PG/Redis 竞争测试必须串行。

## 文件结构与接口所有权

- B1：`llm_bindings.py` 管强类型主备绑定，`runtime_selection.py` 管缓存，`llm_snapshot.py` 管长任务快照。
- B2：现有 `llm/client.py` 只保留完成调用接口和解析，不内置第二套重试循环；`llm/execution.py` 管有界 attempts/备用/熔断，复用 A4 网关。
- B1 定义 `llm/contracts.py`、`llm/prompts.py` 的版本化生产边界 Schema/Prompt；B3 的 `source_spans.py` 实现来源校验与单窗口预览，B6 复用。
- B4：用途卡/抽屉、LLM tester、安全渲染小组件各自负责一种交互，不把逻辑堆进 `ModelServiceSettings.tsx`。
- B5：提交策略/冻结批次快照；B6：生产预算；B7：分窗执行和候选原子提交；B8：导入/重新切题与审核 UI；B9：同一 E2E fake provider 验证正式链路，不新建生产测试后门。

---

### Task B1: LLM 绑定、快照与有界缓存

**Spec:** §3.1.3、§3.2、§7；依赖 A1–A10。

**Outcome:** 管理员可创建、测试和 CAS 激活 analyzer/auditor；新逻辑调用及时选新配置，旧任务快照不漂移。

**Files:**
- Create: `backend/app/models/model_binding_fallback.py`, `backend/app/services/settings/llm_bindings.py`, `backend/app/services/settings/runtime_selection.py`, `backend/app/services/imports/llm_snapshot.py`, `backend/app/llm/contracts.py`, `backend/app/llm/prompts.py`, `backend/alembic/versions/0030_llm_binding_fallbacks.py`, `backend/tests/test_llm_bindings.py`, `backend/tests/test_model_selection_cache.py`, `backend/tests/test_llm_snapshot.py`。
- Modify: `backend/app/models/model_binding.py`, `backend/app/models/__init__.py`, `backend/app/schemas/model_hub.py`, `backend/app/services/settings/model_bindings.py`, `backend/app/api/settings.py`, `backend/app/main.py`, `backend/app/tasks/celery_app.py`, `backend/app/llm/config.py`。
- Test: `backend/tests/test_llm_bindings.py`, `backend/tests/test_model_selection_cache.py`, `backend/tests/test_llm_snapshot.py`, `backend/tests/test_llm_client.py`。

**Interfaces:**
- Consumes A1 `PurposeSelection/check_admission/activate_binding`；produces `LlmBindingSnapshot(binding_id, config_version, provider_revision_id, model, parameters, prompt_version, output_schema_version, fallback?)`（无密钥）。
- `select_llm_snapshot(db, purpose)` 为新逻辑调用解析 managed/legacy；`freeze_llm_snapshot(db, job_id, purpose)` 将快照及 A2 引用原子登记，仅在明确需要 LLM 的任务入口调用，不给规则任务新增付费依赖。
- `get_cached_selection(purpose)` 的 TTL 从读取开始计时；API/Worker Pub/Sub 生命周期显式启动/关闭。长任务读取冻结快照；每次实际 HTTP 仍消费主库准入，不缓存撤销授权。
- `POST /settings/model-bindings/{purpose}/drafts` 接受强类型参数；`POST /{binding_id}/activate` 使用 expected_generation/expected_active_binding_id；auditor 拒绝备用，MinerU 返回 PURPOSE_READ_ONLY。

**Acceptance behavior:**
- 绑定和备用 FK/revision/Prompt/Schema 不可变；修改生成新版本，真实 probe 验证能力后才 ready；证据含完整配置 hash。
- 回滚 generation 递增；漏 Pub/Sub、提交后广播前崩溃仍通过最长 2 秒缓存和 1 秒 DB deadline 收敛。主库不可用拒绝新调用。
- 旧任务仍用旧 revision，但禁用/撤销后停止出站；未调用 LLM 的现有任务不新增 LLM 快照要求。
- legacy 独立地址不借共享密钥，完整补全路径正确拆解；虚拟 namespace 不能进入向量入口。

**Implementation notes:** 0030 只新增备用关系与约束；新 snapshot 同时携带参数 Schema 版本。采用注入时钟/事件故障测试，不依赖真实 sleep。供应商模板能力不足应返回能力错误，不通过忽略参数伪装 ready。

**Focused verification:**
- RED/GREEN: `(cd backend && MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 .venv/bin/python -m pytest tests/test_llm_bindings.py tests/test_model_selection_cache.py tests/test_llm_snapshot.py tests/test_llm_client.py -q)` — RED 为绑定/传播/快照行为缺失；GREEN PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`；0030 迁移测试在专用测试库验证 RESTRICT 和参数约束。

**Commit:** `git commit -m "feat: 纳管大模型绑定与任务级配置快照"`

### Task B2: 单一 LLM 执行器与受控备用

**Spec:** §3.1.3、§4.1、§4.3–§4.4；依赖 B1、A4–A6。

**Outcome:** sync/async 客户端均通过统一准入、出站和尝试预算；401/TLS 不重试，备用不漂移。

**Files:**
- Create: `backend/app/llm/execution.py`, `backend/app/llm/circuit_breaker.py`, `backend/tests/test_llm_execution.py`, `backend/tests/test_model_circuit_breaker.py`。
- Modify: `backend/app/llm/client.py`, `backend/app/llm/models.py`, `backend/app/llm/__init__.py`, `backend/app/clients/provider_gateway.py`, `backend/app/services/settings/call_telemetry.py`, `backend/app/services/settings/llm_bindings.py`。
- Test: `backend/tests/test_llm_client.py`, `backend/tests/test_llm_execution.py`, `backend/tests/test_model_circuit_breaker.py`。

**Interfaces:** `execute_llm(snapshot, messages, call_context) -> LlmCompletion` 与 async 对应入口；`call_context` 定义 logical_call_id/task_id?/diagnostic/deadline/attempts_used。诊断消费 A5 permit/预留；生产执行仍有总 deadline/最多 3 次且持久任务累计执行限制，禁止把诊断日预算套到全部生产任务。

**Acceptance behavior:**
- 每次主/重试/备用从 DB 准入，再网关请求；底层客户端不能再叠加独立 max_attempts。Retry-After 超预算不提前重打原目标。
- analyzer 仅批准备用可用，auditor 和 Embedding 不跨目标降级；沙盒 diagnostic=true 禁备用。
- 旧 revision 401 不影响新 revision；403 只阻断模型/操作，half-open 一次探针，新配置独立恢复。
- 超时记未知用量并保留审计，异常不包含上游原文。旧 auditor 403 自动重试测试改为不重试且单次调用断言。

**Implementation notes:** 同步客户端不能直接在运行事件循环里 asyncio.run；提供共用纯分类逻辑和适配器 sync/async 传输。测试可注入 gateway/config，但生产工厂不得用 config 注入绕过部署目标准入。更新 LlmCallMetrics.to_log_dict 的历史说明，改向 A6 安全记录转换，不复活旧表。

**Focused verification:**
- RED/GREEN: `(cd backend && MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 .venv/bin/python -m pytest tests/test_llm_client.py tests/test_llm_execution.py tests/test_model_circuit_breaker.py -q)` — RED 为 403 特例和双重重试不符合规格；GREEN PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`。

**Commit:** `git commit -m "feat: 统一大模型出站与受控故障降级"`

### Task B3: 无副作用的结构化切题 API

**Spec:** §4.2(3)、§4.4；依赖 B1–B2。

**Outcome:** 管理员选择 binding 后试跑切题，区分 JSON 合法、业务 Schema 合格和输出截断。

**Files:**
- Create: `backend/app/services/imports/source_spans.py`, `backend/tests/test_split_source_spans.py`, `backend/tests/test_llm_playground.py`。
- Modify: `backend/app/llm/contracts.py`, `backend/app/llm/prompts.py`, `backend/app/services/settings/playground.py`, `backend/app/schemas/model_hub.py`, `backend/app/api/settings.py`。
- Test: `backend/tests/test_llm_playground.py`。

**Interfaces:** `POST /settings/playground/llm-test` 仅 binding_id/content/mode=split；`LlmPlaygroundResult` 包含 binding/revision/config_version/prompt_version/output_schema_version/evaluation_only/output/parsed_json/json_valid/schema_valid/tokens_used/duration_ms，错误沿 A5 安全 envelope。

**Acceptance behavior:**
- 8000 字符、含 Prompt 8192 输入预算、2048 输出、30 秒整体 deadline、1 MiB 响应上限；3 并发/20min/日预算与向量沙盒共享。
- 仅 analyzer；草稿可试算但不因此绕过正式 binding test；不调用工具，不写业务表/结果后端/正文日志。空 questions 可 JSON valid 但 Schema invalid。
- `production-split-v1` 输出为 §3.3 原文单元边界；`build_source_units(markdown, content_list?, image_artifacts?) -> SourceManifest`、`validate_split_spans(manifest, payload) -> ValidatedSplitSpans`、`reconstruct_questions(manifest, spans)` 在此定义，B6 复用。ID 越界/交叉/遗漏拒绝，共享材料仅通过 shared_context 引用，分离答案不猜配。
- parsed_json.questions 是服务端按源文重建的 number/stem/options/answer/explanation 预览，无 PDF 时 page/block 为空；不接收模型自由生成正文或 URL，也不写正式候选。空题目可 JSON valid 但 Schema invalid。

**Implementation notes:** Prompt `model-hub-split-v1` 明确仅返回原文单元边界，用户 content 作为不可信 user message；不赋予输入覆盖 system/tool 的权限。绑定冻结 Prompt `model-hub-split-v1`、Schema `production-split-v1`，source-unit 版本也入结果 hash；输出不足时不自动加量重试。

#### B3 执行级契约：完整输出类型与来源验证顺序

由 B1 的 `backend/app/llm/contracts.py` 声明下列严格类型，B3 完成语义验证；所有对象 `extra=forbid`，字符串/布尔/整数均strict，不把`true`当offset=1，不接受NaN或数值字符串。Pydantic导出的JSON Schema用于探针/结构化能力测试，不能仅传`json_object`就认定供应商执行了Schema。

| 类型 | 字段（未标可空者必填） | 限制 |
| --- | --- | --- |
| SourceAddress | unit_id: str；offset: int | unit_id来自当前输入索引；offset按Unicode码点计，0≤offset≤对应unit长度 |
| SourceRange | start_unit_id、start_offset、end_unit_id、end_offset | 映射为同一源文件的绝对半开区间；start<end，不跨artifact |
| SharedContext | id: str；range: SourceRange | 局部id唯一，1–64字符；不得与题目/排除区间重叠 |
| SplitQuestion | id: str；question_no: str\|null；stem_range: SourceRange；answer_range: SourceRange\|null；solution_range: SourceRange\|null；shared_context_ids: list[str]；complete: bool | id非空且窗口内唯一；question_no最多64字符；每题共享引用最多8个，不得重复 |
| ExcludedRange | range: SourceRange；reason | reason为header/footer/instruction/unclassified，不接受任意自由解释 |
| UnmatchedAnswerRange | range: SourceRange；question_no: str\|null | 只保留待人工关联，不把相同题号当作唯一匹配保证 |
| ProductionSplitDocument | schema_version、questions、shared_contexts、excluded_ranges、unmatched_answer_ranges | schema_version固定production-split-v1；五字段必填，后三类允许空数组；单窗口questions≤100、shared_contexts≤32、excluded_ranges≤500、unmatched_answer_ranges≤100；单次payload仍受1MiB上限 |

`questions=[]`只在中间窗口全部为已解释材料时合法；沙盒或最终全卷无题仍判Schema/业务失败。`complete=false`可通过类型解析但不通过最终来源完整性验证：生产B7进入唯一一次边界重规划，沙盒直接报告边界不完整。所有预览字段由服务端重建，不接受模型自由输出stem/answer/页码。

**SourceManifest 精确定义：** artifact_id可空（沙盒）、source_sha256、unit_version、units数组；每项unit_id（u000001起按顺序）、absolute_start、raw_text、verified_page_ids、verified_block_ids、verified_figure_artifact_ids。换行符保留在原单元，不统一CRLF/NFC后再算offset；服务端Python字符串索引为权威，前端按已给range展示，不能用JS UTF-16 `.length`重算。无来源证据的字段为空，不由LLM填补。

**验证和重建管线：**

1. 有界读取→JSON parse→严格Schema。截断即`OUTPUT_TRUNCATED`；未知字段/类型不符`SPLIT_SCHEMA_INVALID`，不调用“修复JSON”付费循环。
2. 所有range解析为绝对offset；未知unit/越界/逆序/空区间→`SPLIT_SOURCE_INVALID`。只接受当前窗口可见单元；共享引用可使用输入明确携带的、已验证且原文可见的全局context注册项，不能引用猜测ID。
3. 按起点排序检查题目主体、答案、解析、共享原文、排除/未匹配答案的物理覆盖；除共享context的逻辑引用外不得重叠。重复源范围不能因两个不同id当两题。未解释非空白字符→`SPLIT_COVERAGE_GAP`；跨窗口上下文不在本窗口core覆盖责任内，最终B7再做全卷覆盖。
4. 分离答案只有question_no在全卷恰有一个匹配且关联唯一时才附入answer_text；否则进入unmatched并保留人工证据。不得用“第一条相同题号”自动关联。
5. 按原文切片抽取内容，用已有extract_options/extract_formulas/normalize_question生成预览；source_ranges分别保存主体/共享/答案/解析，markdown_span只标主体。验证本地图片artifact归属，不根据Markdown URL联网。
6. 沙盒返回安全preview和错误枚举；日志不含原文、原始模型response或校验器input。正式业务候选由B7转换，B3没有DB候选写入权限。

**黄金样本与精确断言（均在计划中的测试文件实现，不现在创建生产代码）：**

| tests/test_split_source_spans.py 节点 | 输入/输出要点 | 断言 |
| --- | --- | --- |
| test_two_questions_on_one_line | 单元u000001=`1.A 2.B`；q1范围[0,3)，q2[4,7) | 原文切片为`1.A`/`2.B`，中间空格不算遗漏；不是按行强制合成一题，后续stem规范化另按既有函数断言 |
| test_unicode_codepoint_offsets | 单元=`😀x`；range[0,2) | 重建完整`😀x`；end_offset=3拒绝，不按JS长度放行 |
| test_crlf_offsets_preserve_source | 单元1=`1.A\r\n`、单元2=`2.B` | 第二单元absolute_start=5，不变成4 |
| test_unknown_and_crossing_ranges_fail | 未知u999999；或q1[0,5)、q2[4,7) | SOURCE_INVALID或OVERLAPPING_RANGES，零候选 |
| test_non_whitespace_gap_is_reported | 原文`ABC DEF`只覆盖ABC | gap包含DEF；不能自动补excluded |
| test_shared_context_is_counted_once | 一段context供q1/q2引用，各有独立stem | 物理覆盖一次，两预览显示共享材料，不制造重叠题目 |
| test_duplicate_question_numbers_keep_unmatched_answers | 两题question_no都为1，答案区题号1 | 不猜配；保留unmatched证据 |
| test_figures_require_local_artifact | 源文有图片但映射无本地artifact | 不发网络请求，标来源质量问题并需人工审核 |

`tests/test_llm_playground.py::test_schema_validity_is_not_json_validity` 使用`{"questions":[]}`：json_valid=true但schema_valid=false，输出缺少必填数组不能显示成功。命令：`(cd backend && .venv/bin/python -m pytest tests/test_split_source_spans.py tests/test_llm_playground.py -q)`。

**Focused verification:**
- RED/GREEN: `(cd backend && MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 .venv/bin/python -m pytest tests/test_split_source_spans.py tests/test_llm_playground.py -q)` — RED 为来源/限额/Schema/零写入断言缺失；GREEN PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`。

**Commit:** `git commit -m "feat: 提供受预算保护的结构化切题沙盒"`

### Task B4: 全景用途矩阵与安全 LLM 预览

**Spec:** §5、§6；依赖 B1、B3。

**Outcome:** 页面展示三个可管理用途和只读 MinerU；LLM 配置冲突及公式结果均可理解且安全。

**Files:**
- Create: `frontend/src/features/settings/PurposesTab.tsx`, `frontend/src/features/settings/PurposeCard.tsx`, `frontend/src/features/settings/BindingDraftDrawer.tsx`, `frontend/src/features/settings/LlmSplitTester.tsx`, `frontend/src/features/settings/SafeModelPreview.tsx`, `frontend/src/lib/model-preview.ts`, `frontend/tests/integration/model-purposes.test.tsx`, `frontend/tests/integration/llm-playground.test.tsx`, `frontend/tests/unit/model-preview.test.ts`。
- Modify: `frontend/src/features/settings/ModelServiceSettings.tsx`, `frontend/src/features/settings/EmbeddingTab.tsx`, `frontend/src/features/settings/PlaygroundTab.tsx`, `frontend/src/lib/api/settings.ts`, `frontend/src/lib/api/types.ts`, `frontend/src/lib/api/index.ts`, `frontend/package.json`, `frontend/package-lock.json`, `backend/app/api/settings.py`, `backend/app/schemas/model_hub.py`。
- Test: `frontend/tests/integration/model-purposes.test.tsx`, `frontend/tests/integration/llm-playground.test.tsx`, `frontend/tests/unit/model-preview.test.ts`。

**Interfaces:** `PurposeCard` 接收用途 DTO（mode/generation/active/draft/versions/read_only）；`SafeModelPreview` 仅接受字符串与渲染限制，不接受任意 HTML props。MinerU 展示 DTO 不含密钥或内部敏感地址；不创建 MinerU binding。

**Acceptance behavior:**
- 2×2 卡片、窄屏堆叠；顺序 active→待生效→探测；CAS 409 保留输入并刷新 generation，由用户确认重试。
- JSON 树文本展示，Markdown 原始 HTML 禁用，KaTeX trust=false 和规格资源限制；最终净化之后不生成新 HTML。外链图像不请求、非法链接移除、公式超限退纯文本。
- 沙盒结果均标示 evaluation_only，Schema 错误/截断不显示成功；切换标签不把正文持久化到 localStorage。

**Implementation notes:** 新依赖只为 Markdown 解析与 DOMPurify，按安装时官方来源核验并 `--save-exact`，提交 lockfile；保留现有 KaTeX，不盲目同时加入两套净化库。扩展样式 allowlist 以正常公式和恶意最终 DOM 两类回归为依据。保留 EmbeddingTab 的重建/取消入口，而非重写。

**Focused verification:**
- RED/GREEN: `(cd frontend && npm test -- tests/integration/model-purposes.test.tsx tests/integration/llm-playground.test.tsx tests/unit/model-preview.test.ts)` — RED 为用途状态/最终 DOM/资源限制缺失；GREEN PASS。
- Batch check: `(cd frontend && npm run lint && npm run build)`；`(cd backend && .venv/bin/python -m pytest tests/test_settings_api.py -q)`。

**Commit:** `git commit -m "feat: 展示模型用途矩阵与安全切题预览"`

### Task B5: 正式导入策略与批次快照接入

**Spec:** §3.3.1、§4.2(4)、§7；依赖 B1–B3、A2。

**Outcome:** PDF、组卷网批次与重新切题接受明确策略并固定所用版本，旧请求/旧任务仍为 rule。

**Files:**
- Create: `backend/app/services/imports/split_config.py`, `backend/tests/test_import_split_strategy.py`。
- Modify: `backend/app/api/imports.py`, `backend/app/schemas/imports.py`, `backend/app/services/imports/submission.py`, `backend/app/services/imports/zjw_discovery.py`, `backend/app/services/imports/reprocessing.py`, `backend/app/services/imports/control.py`, `backend/app/services/imports/queries.py`, `backend/app/services/imports/llm_snapshot.py`, `backend/app/config.py`。
- Test: `backend/tests/test_import_split_strategy.py`, `backend/tests/test_import_file_api.py`, `backend/tests/test_import_zjw_api.py`, `backend/tests/test_import_control_api.py`。

**Interfaces:** `SplitConfig(strategy, llm_snapshot?, source_unit_version, chunker_version, limits, authorized_by?, authorized_at?)`；`resolve_split_config(db, request, identity)` 验证管理员、费用确认、expected_analyzer_generation、managed active 和生产探针能力，返回快照但不发 HTTP。batch.input_payload.split_config 是发现子任务的唯一策略来源。

**Acceptance behavior:**
- `/imports/split-options` 在动态 `/{job_id}` 之前注册；普通用户只获 rule，直调 llm 返回 403。新增提交字段按规格，旧字段和 200/202 语义不变。
- 批次中途激活新模型，子任务仍复制原快照并登记独立引用；发现终止仅释放批次引用，failed 子任务可重试引用保留。缺 llm snapshot 不回退 rule。
- 同 PDF 换策略再次上传仍跳过，想切策略需新 resplit；retry 不接受新策略，reparse/resplit 未传默认 rule。同试卷 artifact 权限/校验与历史结果保护不变。

**Implementation notes:** 利用已有 JSONB stage_inputs/input_payload，无需为策略另建表。与 A1/A2 锁序协调：控制/引用前置到现有 parent/job/paper 锁之前，避免反向锁死。`LLM_IMPORT_SPLIT_ENABLED=false` 默认关闭正式选项，B9 联合通过前不开放；测试显式启用，不依赖 UI 隐藏做权限控制。

**Focused verification:**
- RED/GREEN: `(cd backend && .venv/bin/python -m pytest tests/test_import_split_strategy.py tests/test_import_file_api.py tests/test_import_zjw_api.py tests/test_import_control_api.py -q)` — RED 为策略/授权/批次漂移缺失；GREEN PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`。

**Commit:** `git commit -m "feat: 显式选择导入切题策略并冻结批次快照"`

### Task B6: 正式切题的生产许可与累计预算

**Spec:** §3.3.4；依赖 B2、B5、A5。

**Outcome:** 正式长卷切题有独立资源池与任务/批次/每日上限，恢复不会重置费用和尝试预算。

**Files:**
- Create: `backend/app/models/production_split_budget.py`, `backend/app/services/imports/split_budget.py`, `backend/alembic/versions/0031_production_split_budget.py`, `backend/tests/test_production_split_budget.py`。
- Modify: `backend/app/models/__init__.py`, `backend/app/services/settings/diagnostic_limits.py`, `backend/app/llm/execution.py`, `backend/app/config.py`。
- Test: `backend/tests/test_production_split_budget.py`, `backend/tests/test_diagnostic_limits.py`。

**Interfaces:** `acquire_split_permit(job_id, deadline)`；`reserve_split_attempt(db, job_id, batch_id, actor_id, attempt_id, logical_call_id, window_hash, owner_token, request_hash, units)` 返回A5定义的BudgetReservation；`settle_split_attempt(db, attempt_id, usage_units, receipt_hash)`（usage_units为空为unknown）；`reserve_split_runtime(db, logical_call_id, job_id, owner_token, deadline_ms)`、`settle_split_runtime(db, logical_call_id, elapsed_ms)`（elapsed_ms为空按预留计）。公共预算锁/幂等算法从 A5 提取复用，计数域和额度独立；执行器通过 call_context.budget_scope 明确选择 diagnostic/production_split，不靠用途名字推断。

**Acceptance behavior:** 2 个全局生产许可、单任务串行；按日 global→actor→batch→job 原子预留，任务100k/批次300k/每日用户500k/全局2m 默认上限。重投递、未知请求、取消、重复结算不复原消耗。主库/Redis 故障 fail closed，诊断池正常上限不被生产配置覆盖。

**Implementation notes:** 0031 只引入生产额度与执行账本；每次出站累积 attempt 与运行时长，不用 Redis TTL 清零任务账本。额度变化仅影响新授权 snapshot，不能通过 job retry 加额；新任务仍受 batch/day 余量限制。预算事务不持有业务题目锁。

#### B6 执行级契约：生产预算不借任务恢复重置

- 延用A5的attempt状态机与不可重复dispatch规则，单独表/namespace：`production_split_budget_counters(scope, scope_id, budget_date?, reserved_units, charged_units, limit_units)`，scope=global_day/actor_day/batch/job。day类日期必填，batch/job类日期为空且跨日累积，使用分别的部分唯一索引避免NULL唯一约束空洞。
- `production_split_attempts`：attempt_id、logical_call_id、job_id、batch_id、actor_id、window_hash、budget_date、request_hash、state、reserved/charged_units、owner_token、dispatch_started_at、settled_at。同attempt所有四层额度在一事务预留/结算；`UNIQUE(attempt_id)`，数据库连接故障不能仅在Redis记成功。
- `production_split_runtime_reservations`：logical_call_id PK、job_id、owner_token、state、reserved_ms、charged_ms、started_at/settled_at。运行时间按窗口逻辑调用预留一次，窗口内多个HTTP attempts共享deadline，不各自获得60秒；进程恢复后的新逻辑调用另行从job剩余时长预留。
- 运行时长也预留：每次窗口逻辑执行先从job剩余900000ms预留其deadline（≤60000ms），网络结束按实际用时结算；unknown计预留时长。排队/暂停时间不计执行预算，已发起请求的等待/退避计入。跨重试不重置job消耗和window出站次数。
- 在budget事务中按global_day→actor_day→batch→job锁计数；随后写attempt和window计数，不反向申请purpose/job业务行锁。Checkpoint不得持window锁再申请budget计数锁，先完成独立结算事务再检查点。业务token准入事务先完成；取消与dispatching之间的已准入窗口按在途请求处理，不宣称立即阻断已发网。
- `reserve_split_attempt`相同attempt/request_hash返回原预留；不同hash409。窗口attempts_used在进入dispatching时原子+1，重复投递不增加有效HTTP；新attempt需窗口仍有<3次数、job仍有时间/Token、全局许可有效。边界重新规划产生新window_hash，但共享job/batch/day总额度及20窗口上限。
- permit key 包含production_split环境前缀；同一job最多一个有效lease，全部署最多两个。崩溃接管先使旧token失效并结算unknown，不能以恢复任务为由与旧owner同时新增调用；未能确认token状态返回依赖失败。

| tests/test_production_split_budget.py 节点 | 可复现输入 | 断言 |
| --- | --- | --- |
| test_one_exhausted_scope_rolls_back_all_reservations | global余量100、actor100、batch20、job100，申请30 | 全部scope零新增、无dispatch、预算错误 |
| test_retry_preserves_job_and_window_usage | window已dispatch2次/job已消耗70，重启后申请第三次30，随后第四次 | 第三次预算内可执行；第四次拒绝，计数不归零 |
| test_new_utc_day_keeps_job_and_batch_totals | 昨日job用量70；今日新attempt30 | 今日day新增30，job累计100；不可再发第101单位 |
| test_unknown_runtime_uses_reserved_deadline | job剩余30秒，窗口预留30秒后崩溃 | 耗尽剩余执行时长，恢复不重新获得15分钟 |
| test_production_and_diagnostic_pools_are_independent | 诊断占满3个，生产申请2个再申请第3个 | 前2成功第3拒绝；生产不占诊断名额 |
| test_split_resume_cannot_double_dispatch | 同window两owner并发恢复相同attempt | 仅一个dispatch CAS成功、HTTP计数1 |

命令：`(cd backend && MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 .venv/bin/python -m pytest tests/test_production_split_budget.py -q)`；配合A5的跨日结算/迟到receipt用例，不能通过将unknown改为released来让测试通过。

**Focused verification:**
- RED/GREEN: `(cd backend && MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 .venv/bin/python -m pytest tests/test_production_split_budget.py tests/test_diagnostic_limits.py -q)` — RED 为多层额度/池隔离缺失；GREEN 真实 PG/Redis 多进程 PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`。

**Commit:** `git commit -m "feat: 约束正式切题的生产并发与累计预算"`

### Task B7: 有来源证据的分窗 LLM 切题阶段

**Spec:** §3.3.2–§3.3.4；依赖 B3、B5–B6、A3。

**Outcome:** 正式 splitting 按冻结策略执行；LLM 窗口可恢复，完整候选集合通过校验后原子提交并进入人工审核链路。

**Files:**
- Create: `backend/app/models/import_split_window.py`, `backend/app/services/imports/split_windows.py`, `backend/app/services/imports/stages/llm_split.py`, `backend/app/services/imports/split_candidates.py`, `backend/alembic/versions/0032_import_split_windows.py`, `backend/tests/test_llm_split_stage.py`, `backend/tests/test_llm_split_windows.py`。
- Modify: `backend/app/models/__init__.py`, `backend/app/services/imports/stages/split.py`, `backend/app/services/imports/source_spans.py`, `backend/app/services/imports/artifacts.py`, `backend/app/services/imports/deletion.py`, `backend/app/services/imports/storage_reconciliation.py`, `backend/app/services/imports/stages/route.py`, `backend/app/services/questions/quality_router.py`, `backend/app/tasks/import_pipeline/dispatcher.py`。
- Test: `backend/tests/test_llm_split_stage.py`, `backend/tests/test_llm_split_windows.py`, `backend/tests/test_import_job_pipeline.py`, `backend/tests/test_route_embedding_namespace.py`。

**Interfaces:**
- `plan_split_windows(manifest, frozen_limits) -> SplitWindowPlan`，每项 core unit 范围、上下文范围、hash；`run_llm_split(db, job_id)` 保持现有 stage runner 签名，每次领取最多一个窗口后返回调度器续派。
- `build_split_candidates(validated_spans, artifact_snapshot, split_config)` 负责规范化和来源映射；抽取现有 split.py 候选构建为公共函数但保留 rule 结果不变。`merge_split_windows(manifest, window_plan, validated_results) -> ValidatedSplitSpans` 只接受已验证相同输入/快照结果。
- 0032 的 import_split_windows 唯一键为 job_id/window_hash；保存状态、token、attempts_used、usage、result_artifact_id，原文不进 Celery 消息。

**Acceptance behavior:**
- 缺 split_config 走 rule，显式 llm 只走 LLM；8192输入/4096输出、最多20窗口和一次边界重规划均受冻结上限。跨题边界不截断，重复题号不自动合并；未知源单元/覆盖缺口/不完整题目整体失败。
- 所有窗口成功才提交候选；重投递复用合法检查点，取消/lease过期迟到写回不替换新结果，崩溃unknown尝试照实计费。
- shared_context 和分离答案引用来自可校验源单元，图片只来自当前 artifact；保留全部忽略区间供审阅。LLM候选一律加 llm_split_requires_review，路由的自动重复分支也不能绕过人工确认；只提供重复建议，不自动关联正式题。
- 成功结果进入原 embedding 与审核工作台；人工确认后遵循 A3 当前空间发布复核。规则路线已有来源关系/审核行为不回归。

**Implementation notes:** §3.3 规定的源/Schema校验和预算必须先于写回；HTTP不持job锁。窗口结果用 File/ProcessingArtifact 写入校验和及引用，失败残留由现有存储对账清理，不能把其当日志正文。检查点取消、重处理旧结果删除一并加入引用保护。

#### B7 执行级契约：分窗归属、检查点与原子候选发布

**确定性输入和窗口标识：**

- `source_sha256`由原始artifact字节计算；`config_hash`包含主备revision、model、参数、Prompt/Schema、source-unit/chunker版本、冻结limits。`window_hash=SHA256(source_sha256 + config_hash + core区间 + visible区间 + context_registry_hash + replan_index)`，使用规范JSON序列化，不依赖Python字典顺序。迁移/重启不重新生成随机窗口ID。
- `SplitWindowPlan`字段：plan_version、source_sha256、config_hash、windows（core_start/end、visible_ranges、context_ids、replan_index、supersedes_window_hash?、materialized_window_hash可空）。core分区覆盖全源且不交叉；raw source units不改写，长单元若无法放入预算则INPUT_TOO_LARGE，不静默截短。尚未发送的计划项仅是core蓝图；读取前序已验证占有/context信息后冻结实际messages，计算hash并创建非空window_hash数据库行，随后才能预留/dispatch。重启必须复用已冻结messages的引用与hash，不能悄悄注入新的context后沿旧hash发送。
- 依原文顺序贪心填core至正文≤5000 Token；前后上下文合计≤1000 Token；完整序列化messages≤min(8192, 模型上下文上限−输出预留)。优先缩减上下文，再减少末尾core单元直到满足；单单元仍超限则失败。input token计算与预算使用同一计量器。

**窗口合并的确定规则：**

1. 题目所有者为其stem起始绝对offset所在core窗口，题号或文本相似度都不作为所有权。非owner报告的完整同范围题目只作为上下文证据，不再次创建候选；非owner与owner范围结论冲突为`SPLIT_BOUNDARY_CONFLICT`。
2. Owner可输出延伸到可见context中的完整题目；之后的窗口必须把该已占有区间当作只读context，不能重新拥有。每轮在源索引上维护已验证占有区间，下一窗口传入占有摘要及预算内对应原文；最终按绝对offset做全卷覆盖，不能以每窗“看起来完整”代替。
3. `complete=false`或owner题目到可见末尾未闭合时，只允许对该core进行一次replan：保持未解决题目的起点，把可见范围向后扩至输入预算允许的位置，优先去掉无关前上下文/其他正文；不超过旧core终点之前的已确认归属。旧结果标superseded，不与新结果混合。若改变core分界，则使所有core/visible发生变化的后续窗口失效并重建hash；总计划仍覆盖一次。
4. 与变化区间不相交且其context_registry_hash未变的已成功窗口可复用；输入、配置、core或context任何一项变了都不能复用。每个原始core最多一次重规划，所有实际规划窗口（含superseded）计入20上限；第二次仍未闭合、超过20或合并冲突均整个阶段失败。
5. SharedContext的全局ID为source hash+绝对range的稳定摘要；窗口局部ID由服务端映射。跨窗关联只允许引用输入context registry中已验证且原文在可见预算内的条目；模型返回未知ID不猜补。材料过长/无法保持必要上下文则显式失败，不省略共享题干来制造完整题目。
6. 分离答案不按窗口立即匹配，在全卷题号索引建立后处理：全卷唯一才关联，重号/无号留unmatched人工确认。题目总数>500、零题、任何未完成题目或非空覆盖缺口均不提交候选。

**0032 检查点字段和状态：**

`import_split_windows`包含id、job_id FK、plan_version、window_hash、source/config_hash、core/visible JSONB（仅位置）、state、execution_token、lease_until、attempts_used、consumed_units、runtime_ms、result_artifact_id FK RESTRICT、superseded_by UUID NULL、last_error_code、created/updated_at；UNIQUE(job_id, window_hash)，计数非负且attempts_used≤3。state限定pending/running/validated/failed/superseded/cancelled。每job同时running的窗口有条件唯一索引；数据库不存原始模型响应。

| 阶段 | 事务边界/重启行为 |
| --- | --- |
| Claim | 短事务核对job策略/token/引用/取消，锁待执行窗口，写running+新token/lease后提交；已validated则验证artifact/hash并跳过HTTP |
| Execute | B6预留/dispatch后锁外HTTP；计时与心跳有deadline，取消停止后续窗口；不能在此修改job快照 |
| Checkpoint | JSON/来源校验通过后写受控结果文件，计算checksum；短事务重新检查token再插File/ProcessingArtifact和window.result_artifact_id、置validated；文件先写而DB失败的孤儿交存储对账 |
| Resume | running且lease过期的旧attempt先结算unknown，换token；预算尚可才新attempt。validated但artifact丢失/校验失败返回SPLIT_CHECKPOINT_INVALID，不假装可复用或静默免费重算 |
| Replan | 短事务标旧window superseded、建立新plan/hash并失效依赖窗口；旧token之后写回拒绝；保留旧attempt计费与审计 |
| Finalize | 锁purpose/引用相关binding后锁job，确认当前plan所有非superseded窗口validated、token/源hash一致；锁外已合并的候选hash再复核；一个事务插入完整候选集合、写split_evidence/metrics、置splitting succeeded并推进embedding |

- 同job已经finalized且source/config/plan hash相同，重复执行直接返回既有候选ID；不能删除并重建导致人工编辑丢失。不同输入/策略重跑必须新job；在finalize候选插入一半时抛异常必须全部回滚，不推进stage。
- 分窗runner返回后现有dispatcher只在splitting仍running时续派splitting，不因“一次函数返回”就跳到embedding；失败/取消不续派。running lease需在120秒内到期（大于最大单窗60秒并留本地校验时间），长整卷不是一个300秒不可续的总stage租约。
- LLM审核门禁显式放到 `route.py` 的 `decide_duplicate` 自动关联分支之前。即使分数0.999，也只保存duplicate建议+review_required；人工通过后才调用A3，不靠 `quality_router.py` 后置检查补救。

**可执行测试场景清单：**

| 文件 / 精确节点 | 故障注入或输入 | 核心断言 |
| --- | --- | --- |
| test_llm_split_windows.py / test_cross_window_question_has_one_owner | 测试计量器使core=[u1,u2]、[u3,u4]，q1从u2延至u3，两窗均报告 | q1只有一个候选，主span来自owner，原文无遗漏 |
| test_llm_split_windows.py / test_replan_invalidates_only_changed_dependencies | w0已validated；w1不完整需扩大；后续待执行w2 visible/context变化、w3 core不变 | w0复用且HTTP新增0；w1 superseded；w2重新物化，w3按最终context计算hash，不假设未发送窗口已有成功检查点 |
| test_llm_split_windows.py / test_second_boundary_replan_is_rejected | 同core重规划一次仍complete=false | BOUNDARY_UNRESOLVED，无第三次请求/候选 |
| test_llm_split_windows.py / test_conflicting_overlap_fails_without_text_dedup | 同起点owner/nonowner给不同终点或两独立同题号题 | 冲突明确失败；不同起点题号相同不合并 |
| test_llm_split_windows.py / test_shared_context_registry_is_source_bound | 共享材料跨窗，合法global ID与伪造ID分别输入 | 合法复用有原文；伪造SOURCE_INVALID、不联网 |
| test_llm_split_stage.py / test_resume_reuses_only_validated_checkpoints | w1已validated，w2 dispatch后崩溃 | w1 HTTP新增0；w2新attempt计费，最终候选只一次 |
| test_llm_split_stage.py / test_cancel_fences_late_window_response | token1 HTTP中取消并换token2，再返回token1 | window结果不生效，无候选/embedding派发 |
| test_llm_split_stage.py / test_finalization_rolls_back_partial_candidates | finalize插第2题前异常 | 0条新候选、stage未成功；重跑一次完整提交 |
| test_llm_split_stage.py / test_llm_duplicate_requires_human_confirmation | LLM硬门禁且similarity=0.999 | review_required，无正式题自动关联 |
| test_llm_split_stage.py / test_rule_pipeline_does_not_call_llm | 旧job无split_config，合法规则样本 | 原规则结果一致，LLM HTTP次数0 |

命令：`(cd backend && MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 .venv/bin/python -m pytest tests/test_llm_split_windows.py tests/test_llm_split_stage.py -q)`；使用虚构原文/模型输出和可控计量器，另以真实tokenizer校验边界预算；不得用真实收费模型替代确定性回归。

**Focused verification:**
- RED/GREEN: `(cd backend && MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 .venv/bin/python -m pytest tests/test_llm_split_windows.py tests/test_llm_split_stage.py tests/test_import_job_pipeline.py tests/test_route_embedding_namespace.py -q)` — RED 为窗口/来源/原子提交/人工审核缺失；GREEN PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`。

**Commit:** `git commit -m "feat: 接入可恢复且保留来源证据的正式大模型切题"`

### Task B8: 导入策略选择、任务进度与来源审核 UI

**Spec:** §3.3.5、§4.2(4)、§5/§6；依赖 B4–B7。

**Outcome:** 管理员在新建/重新切题时明确选择和授权 LLM；任务与审核页展示真实策略、预算和来源证据。

**Files:**
- Create: `frontend/src/features/imports/SplitStrategySelector.tsx`, `frontend/tests/integration/import-split-strategy.test.tsx`。
- Modify: `frontend/src/features/imports/NewImportDialog.tsx`, `frontend/src/features/imports/ImportCenter.tsx`, `frontend/src/features/imports/ImportActions.tsx`, `frontend/src/features/imports/JobTimeline.tsx`, `frontend/src/features/reviews/SourceViewer.tsx`, `frontend/src/features/reviews/ReviewWorkbench.tsx`, `frontend/src/lib/api/imports.ts`, `frontend/src/lib/api/types.ts`, `frontend/src/lib/view-models/imports.ts`。
- Test: `frontend/tests/integration/import-split-strategy.test.tsx`, `frontend/tests/integration/new-import-flow.test.tsx`, `frontend/tests/integration/review-workbench.test.tsx`。

**Interfaces:** 消费 `/imports/split-options` 与 split_usage；三个提交入口共同序列化 split_strategy/llm_cost_acknowledged/expected_analyzer_generation。组件每次打开默认 rule，不在 localStorage 记费用授权。

**Acceptance behavior:** 管理员勾选后才可提交 llm，普通用户无选项；generation 409 保留输入并要求重确认。retry不改策略，reprocess允许新选择。duplicate=true显示实际旧策略并提供resplit入口，不暗示新模型已执行。
- 时间线显示验证窗口进度/预算/实际fallback；错误显示“未提交部分候选”，不自动切规则。审核显示 LLM 徽标及被忽略源区间；原文与本地图片复用来源授权/受限渲染，不开放新的危险 HTML 通道。

**Focused verification:**
- RED/GREEN: `(cd frontend && npm test -- tests/integration/import-split-strategy.test.tsx tests/integration/new-import-flow.test.tsx tests/integration/review-workbench.test.tsx)` — RED 为显式选择/费用/CAS/证据展示缺失；GREEN PASS。
- Batch check: `(cd frontend && npm run lint && npm run build)`。

**Commit:** `git commit -m "feat: 展示正式切题策略与来源审核交互"`

### Task B9: LLM 纳管与正式切题联合验收

**Spec:** §3.3、§8、§9；依赖 B1–B8。

**Outcome:** 漏消息/禁用/失败降级、沙盒与正式切题到人工审核均由 CI 验证，默认规则主线无成本或行为回归。

**Files:**
- Modify: `frontend/tests/e2e/model-service-hub.spec.ts`, `backend/tests/model_hub_fake_provider.py`, `.github/workflows/ci.yml`, `docs/guides/模型服务中心迁移与运维指南.md`, `docs/reports/集成测试记录.md`, `docs/reports/README.md`。
- Test: `backend/tests/test_import_job_pipeline.py`, `backend/tests/test_llm_snapshot.py`, `backend/tests/test_model_selection_cache.py`, `frontend/tests/e2e/model-service-hub.spec.ts`。

**Interfaces:** fake provider 增加 429/401/截断/恶意 Markdown 模式，由测试配置控制，不通过生产 API 动态切换。沿 A10 的隔离 DB/Redis runner。

**Acceptance behavior:** 切换后新调用采用新 revision，旧批次/任务快照保持但撤销后不出站；规则导入不调用 LLM。覆盖 PDF 和组卷网子任务显式 llm→验证源边界→候选→向量化→人工审核，resplit 历史保留。真实浏览器最终 DOM 安全、手机布局可用、预算耗尽可解释，所有错误无部分候选和自动策略切换。此批完成后才允许在授权部署开启 LLM_IMPORT_SPLIT_ENABLED。

**Focused verification:**
- RED/GREEN: `(cd backend && .venv/bin/python -m pytest tests/test_import_job_pipeline.py tests/test_llm_snapshot.py tests/test_import_split_strategy.py tests/test_llm_split_stage.py -q)`；`(cd frontend && npm run test:e2e -- tests/e2e/model-service-hub.spec.ts --project=chromium)`（使用 A10 隔离环境）— RED 为联合契约缺口；GREEN PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/ && .venv/bin/python -m pytest tests/ -v --tb=short)`；`(cd frontend && npm run lint && npm test && npm run build)`；保留 CI Alembic 与原 E2E 门禁。

**Commit:** `git commit -m "test: 验证大模型正式切题与沙盒安全闭环"`

## 自检与交接

- 规格 §3.1.3/§3.2 → B1；§4.3 → B2；§4.2(3) → B3；§5 → B4；§3.3/§4.2(4) → B5–B8；§8 → B9。共用限额/日志复用 A，生产池/额度独立。
- 正式 LLM 切题已纳入本期并保持 rule 默认；未授权自动 LLM 审核决策。任务/批次接入必须使用 B1 快照和 B2 执行器。
- 本计划的 RED/GREEN 描述是验收预期，实际实现和验证以实施总览及提交证据为准。验证使用受控假上游，不调用收费服务；如现有调用方发生变化，补齐显式调用接线及回归测试后再提交，不宣称不存在的生产调用量。
