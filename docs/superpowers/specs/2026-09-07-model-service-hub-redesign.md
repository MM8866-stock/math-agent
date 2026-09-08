# 模型与 AI 服务中心重构设计规格 (Model & AI Service Hub Redesign Spec)

> **状态：** 第四版——已纳入 Round 2 修订与用户确认的正式 LLM 切题方向；已批准并执行中，逐任务完成状态以[实施总览](../plans/2026-09-07-model-service-hub-execution-overview.md)及验证证据为准
>
> **日期：** 2026-09-07
>
> **所属流程：** Superpowers brainstorming / writing-plans；用户确认“规则 / LLM 显式可选、默认规则、失败不静默切换”，并要求同步生成实施文档；不包含业务代码实现
>
> **适用范围：** 系统设置 - 模型与 AI 服务中心全景升级 (前端页面 + 后端 API + 契约 + 出站安全 + 切换一致性)
>
> **设计依据：** [交互原型 (Generative UI Prototype)](file:///Users/mac/.gemini/antigravity/brain/8800af2e-abcc-4d8a-8290-e080432ab1ed/model_settings_redesign_prototype.html)

---

## 1. 背景与问题诊断

当前 MathAgent 的模型设置页面（`/settings/models`）主要围绕早期的单一题目向量配置演进，暴露出以下关键结构性短板：

1. **AI 能力覆盖单一（仅开放题目向量，核心大模型散落于配置）**：
   - 当前页面仅暴露 `question_embedding`（题目向量）配置。
   - 现有 LLM 客户端配置由 `.env` 与 `backend/app/llm/config.py` 解析；当前正式导入 `splitting` 阶段采用规则切题，并非已经调用 LLM。本次纳管 analyzer/auditor，并新增显式可选的正式 LLM 切题，不把历史客户端当作已接入的生产能力。
   - `MinerU` 具有异步任务提交、轮询与下载生命周期，未形成明确管理边界。
2. **服务商连接体验初级且缺乏安全出站边界**：
   - 添加表单硬编码默认 SiliconFlow，缺乏主流厂商预设。
   - 缺乏单兵连通性与网络往返延迟 (Ping/ms) 探测。
   - 缺乏在线可用模型自动拉取 (`/v1/models`)。
   - 对本地 Ollama / 本地 MinerU 缺乏严格的出站隔离策略，存在直接配置内网地址引发的 SSRF（服务端请求伪造）风险。
3. **缺乏在线验证与调试沙盒（Playground 体验盲区）**：
   - 现存“测试当前草稿”仅为底层连接黑盒测试，仅返回布尔值。
   - 业务管理员在上线新模型或调整阈值前，无法进行双题余弦相似度试算，也无法验证大模型结构化切题与 LaTeX 公式提取表现。
4. **可观测性与用量审计薄弱**：
   - 变更记录仅有历史版本号罗列，缺乏调用频次、Token 消耗分布、耗时表现与异常告警。

本设计将 `/settings/models` 升级为 **“模型与 AI 服务中心”**，提供**全景用途矩阵、服务商生态管理、在线调试沙盒与可观测性看板**的完整闭环，并严格锁定生产级安全与数据一致性边界。

---

## 2. 核心目标与非目标

### 2.1 核心目标
1. **模型用途矩阵 (Purposes)**：管理 `question_embedding`、`llm_analyzer`、`llm_auditor` 的版本化配置；`mineru_ocr` 本期仅展示部署配置来源与运行状态，不开放草稿、启用或热切换。
2. **严格出站安全与服务商管理 (Providers)**：
   - 公网 SaaS 服务商（SiliconFlow, DeepSeek, DashScope, OpenAI）强制 HTTPS、DNS 固定、公网 IP 校验与防重定向。
   - 本地/内网服务（Ollama / 本地 MinerU）必须通过服务端部署层预先登记白名单目标与端口，禁止由前端自由录入任意私有 IP/网段，严防 SSRF。
3. **安全与受限的在线调试沙盒 (Playground)**：
   - 提供“题目向量相似度比对”（正确对齐 `0.92` 建议复核与 `0.98` 自动去重阈值）与“大模型结构化切题测试”。
   - 实施严格的输入字符数、输出 Token 预算、并发限制与 XSS 净化。
4. **调用指标与版本审计 (Observability & Audit)**：
   - 阶段一即启动调用指标与结构化审计收集。
   - 展示调用量、Token 统计大盘、实时流水日志及不可变配置版本快照。
5. **正式导入 LLM 切题**：本地 PDF、组卷网批次及重新切题允许显式选择 `rule/llm`；默认 rule，LLM 结果经来源与结构校验后进入现有候选题、向量化和审核流程。规则与 LLM 不自动互相降级，未授权自动 LLM 审核决策。

### 2.2 非目标
- 本期不实现 SaaS 多租户计费结算与商业充值网关。
- 本期不引入底层复杂的自动化 Prompt 微调或模型训练流水线。
- 本期不修改数据库底层已稳定运行的 pgvector 扩展及 1024 维向量索引定义（向量维度固定为 1024）。
- 本期不把 LLM 设置为全局默认，不实现自主工具调用、多模型投票、自动补写题目答案或全自动 LLM 审核。LLM 切题首版候选必须人工确认，不因模型自报置信度直接自动入库。

---

## 3. 架构拓扑、数据流与一致性保证

### 3.0 系统架构拓扑

```mermaid
graph TD
    Client["前端控制台 (/settings/models)"]
    API["FastAPI 设置路由 (/api/v1/settings/*)"]
    Gateway["ModelProviderHttpGateway (安全出站网关)"]

    subgraph StorageLayer ["数据持久层 (PostgreSQL)"]
        DB_Binding[("model_bindings<br/>(用途版本/参数快照)")]
        DB_Provider[("model_providers & revisions<br/>(服务商/密文/不可变修订)")]
        DB_Policy[("review_policies<br/>(审核与去重阈值)")]
    end

    subgraph OutboundBoundary ["出站访问控制边界"]
        PublicEgress["公网策略: 严格 HTTPS / DNS固定 / 拒绝内网IP / 禁重定向"]
        AllowlistEgress["内网白名单: 仅允许运维预置目标 (如 127.0.0.1:11434)"]
    end

    subgraph ExternalAI ["外部与本地模型提供方"]
        SF["SiliconFlow (bge-m3 / DeepSeek-V3)"]
        DS["DeepSeek 官方 API"]
        Dash["阿里云百炼 (Qwen2.5)"]
        Ollama["本地 Ollama (仅白名单端口)"]
        MinerU["MinerU OCR 服务"]
    end

    Client -->|HTTPS + Bearer Token| API
    API --> DB_Binding
    API --> DB_Provider
    API --> DB_Policy
    API --> Gateway
    Gateway --> PublicEgress
    Gateway --> AllowlistEgress
    PublicEgress --> SF
    PublicEgress --> DS
    PublicEgress --> Dash
    AllowlistEgress --> Ollama
    AllowlistEgress --> MinerU
```

---

### 3.1 激活生命周期与并发一致性不变量 (Critical Invariants)

为解决只读一致性、并发启用竞争与长任务跨版本漂移问题，系统确立以下不可逾越的执行不变量：

#### 1. 题目向量全量重建与切换不变量
1. **单活跃版本约束**：保留 `UNIQUE (purpose) WHERE status='active'` 条件索引；新增用途控制行管理当前绑定与单调递增 `generation`，二者在同一事务中更新（见 §3.2）。
2. **继承并补全既有切换事务保障**：保留 `backend/app/services/settings/embedding_rebuilds.py` 的以下保护，不能仅复制函数而忽略其他写入路径：
   - 切换事务内对 `EmbeddingRebuildJob`、新老 `ModelBinding` 执行 `SELECT ... FOR UPDATE` 行锁。
   - 执行 `LOCK TABLE questions IN SHARE MODE`，防止切换扫描期间题目被并发写入/删除。
   - 校验所有正式题均已完成向量计算，且新向量的内容哈希与原题完全一致。
   - 任何外部 HTTP 请求严禁在数据库行锁/表锁内执行。事务中的 `commit/rollback` 会释放锁，必须通过真实并发事务测试确认锁持有至最终提交。
   - 所有相关路径统一按“用途控制行 → 审核策略控制行（如涉及）→ 重建任务（如涉及）→ 按 UUID 排序的绑定行 → questions 表锁（如涉及）→ 题目/候选行”的顺序获取锁。策略更新也先锁 question_embedding 用途控制行；清理与任务引用遵守同一顺序，禁止在持有题目写锁后反向申请用途锁。
   - 切换事务设置 `SET LOCAL lock_timeout='2s'`、`statement_timeout='5s'`，应用侧事务总 deadline 默认 10 秒。超时整体回滚、原 active 保持不变，最多自动重试 3 次并带抖动，随后等待运维处理。锁内只进行最终校验与写入；大题库压测不满足窗口时不得直接上线，需优化增量追赶后复测。
   - 同一用途最多一个未结束重建；提交任务通过事务 outbox 可靠投递。Celery 重复投递须检查任务所有权和幂等状态；取消、恢复、切换均使用同一用途控制行串行化。最终 generation 已变化则拒绝旧任务切换。
3. **只读检索单空间绑定**：
   - 单次检索请求必须在单一向量命名空间 (`embedding_version`) 内完成；绝不允许用旧模型生成的 Query 向量去比对新模型的题库向量。
4. **导入长任务快照隔离**：
   - 导入任务 (`ImportJob`) 在创建时固化 `embedding_binding_snapshot` 并原子登记引用。解析、候选向量生成及其失败重试沿用该快照，不因后台切换改写上下文；快照不保证旧空间持续覆盖切换后的新题。
5. **正式发布是独立的版本校验步骤**：
   - 发布前读取当前向量 binding/generation 和审核 policy/version，锁外为候选准备当前空间向量；不得把旧空间向量改名后复用。
   - 在短发布事务内锁定用途控制行，复核 generation、策略版本、候选内容哈希，并在当前空间重新执行生产去重规则；需要外部审核时先在锁外完成，提交时校验其输入及题库修订仍有效，否则重新评估。
   - 自动发布事务必须原子写入正式题和当前空间向量。统一用途锁串行化发布与切换；并发发布后一个必须看到前一个已提交结果（使用 READ COMMITTED 新语句查询）。所有会改变正式题正文的写入入口遵循相同版本/哈希校验，不得留下被当成有效结果使用的陈旧向量。
   - 任一必要向量缺失/哈希不匹配时，不得把“未检索到”解释为“无重复”；保持候选待处理并触发补齐。人工允许先发布的兼容入口须明确 `embedding_pending`，不得宣称自动去重已完成。
   - 记录独立 `publication_snapshot`（binding、generation、policy、内容哈希和审核依据），不覆盖导入快照。版本冲突最多重做发布准备 3 次，之后返回可重试冲突，不无限循环。

#### 2. 引用安全与旧空间回收

1. 新增持久化引用登记，覆盖 queued/running/可重试 failed 导入、重建和在途检索；绑定 ID 使用外键，不能仅依赖 JSON 路径扫描。迁移必须回填现有任务引用，包括 failed。
2. 引用创建、任务恢复、清理准入均先锁用途控制行及目标绑定；检查 `vector_storage_state` 后登记引用。`cleaning/cleaned` 不允许新引用或旧消息恢复执行。检索在生成 Query 向量前取得短租约，查询完成后释放；租约过期必须停止使用结果，重新准入，不得继续访问已清理空间。
3. 导入引用没有随意到期的 TTL；可重试 failed 默认保留，运维显式结束重试资格才可释放。检索租约默认 60 秒且长于该入口总 deadline；清理等待所有有效租约结束。Worker 每次运行及写回前核对引用和执行 token，拒绝已终止任务的迟到写入。
4. 仅 retired、归档至少 7 天、无有效引用且不在回滚保留窗口内的空间可清理。事务内置 `cleaning` 后再按命名空间分批幂等删除；失败停留 `cleaning` 可恢复，禁止重新激活。删除完成置 `cleaned`，保留绑定、配置审计和 tombstone；不级联删除历史配置。
5. 过期快照返回 `409 SNAPSHOT_EXPIRED`（`retryable=false`），UI 提供“按当前配置新建重跑任务”，需管理员明确操作并保留来源任务 ID。不得自动换模型、重用旧审核结论或无限 Celery 重试。
6. 回滚向量版本必须仍具备当前题集完整向量与哈希；仅保留旧向量不等于可以直接回滚。已清理版本只能基于历史参数创建新绑定并重建，不能复活原命名空间。

#### 3. 大模型秒级热切换不变量
1. **CAS 版本更新**：启用携带 `expected_generation` 和 `expected_active_binding_id`（首次为 null）。锁用途控制行后比较，冲突返回 `409 VERSION_CONFLICT`。generation 每次启用、禁用、恢复及回滚都递增，不随历史 config_version 回退，避免 ABA。重复请求使用幂等键返回原结果，不再次递增。
2. **传播 SLO 与缓存失效**：
   - Redis Pub/Sub 只加速失效，不承担可靠投递；提交后广播 `{purpose, generation}`，旧事件不得覆盖新状态。提交成功但广播前崩溃由有界缓存兜底，不要求为此单独引入消息平台。
   - API 与 Celery 所有配置消费者缓存最长 2 秒（从 DB 读取开始计时，避免慢查询延长陈旧期），过期同步读取主库，读取失败则拒绝新调用。默认 DB 查询 deadline 1 秒；不得无限 stale-while-revalidate 或回退环境配置。
   - 3 秒 SLO 指正常依赖条件下，从事务提交到新逻辑任务选择新配置；按新任务版本选择的 99.9% 达标率观测。进程启动/重连先校验主库。网络分区时保证不继续使用过期配置，不承诺可用性。
3. **任务一致性与安全撤销独立**：LLM 导入任务冻结主备 revision、Prompt 与输出 Schema，后续批次及重试不自动追随 active。每次实际出站（包括重试/备用）均从主库校验用途、绑定、服务商和凭据准入状态；已禁用或撤销立即拒绝，主库不可用返回 503。准入事务不跨 HTTP 持锁；已通过准入的在途请求可能继续执行，UI 必须说明，紧急终止需供应商侧撤销凭据。
4. **MinerU 范围**：本期仅只读观测；已有 OCR 任务继续固定其提交配置/端点直到轮询、下载结束，绝不向新端点查询旧任务 ID。其可编辑绑定与热切换另行设计，不由此状态机实现。

```mermaid
stateDiagram-v2
    [*] --> 草稿态_draft : 创建新版本草稿 (指定 Provider Revision)
    草稿态_draft --> 测试中_testing : 发起单测 (真实探针调用)
    测试中_testing --> 可启用_ready : 探针返回合格且通过 Schema/维度校验
    测试中_testing --> 失败_failed : 认证错误/超时/Schema不符
    失败_failed --> 测试中_testing : 不改配置的重新单测

    state 可启用_ready {
        [*] --> 判定用途
        判定用途 --> LLM热切换 : LLM Analyzer / Auditor
        判定用途 --> 向量全量重建 : Question Embedding
    }

    LLM热切换 --> 生效中_active : CAS 原子更新指针 + 广播缓存失效

    state 向量全量重建 {
        [*] --> 重建任务_queued
        重建任务_queued --> 重建中_running : 批次多进程向量化
        重建中_running --> 就绪切换_ready_to_switch : 题库全部写入新命名空间
        就绪切换_ready_to_switch --> 切换事务_locking : 申请 SHARE 锁校验哈希一致性
        切换事务_locking --> 生效中_active : 哈希与generation校验后提交
        切换事务_locking --> 重建中_running : 校验不全或锁超时后有限重试
        重建中_running --> 重建失败_failed : 异常中断 (原模型不受影响)
        重建失败_failed --> 重建中_running : 重试失败批次
    }

    生效中_active --> 已归档_retired : 被新版本替代
    已归档_retired --> 清理中_cleaning : 仅向量存储子状态：无引用且保留期届满
    清理中_cleaning --> 已清理_cleaned : 幂等删除并保留tombstone
```

---

### 3.2 数据模型与不可变快照定义

#### (1) `model_bindings` 表扩展规范
- `purpose` 支持枚举：`question_embedding` | `llm_analyzer` | `llm_auditor` | `mineru_ocr`。
- 本期仅前三种允许创建绑定；MinerU 枚举预留但写入 API 返回 `PURPOSE_READ_ONLY`。
- 新增 `provider_revision_id` 外键（RESTRICT）并检查其所属 provider；配置内容创建后不可修改，调整参数生成新 binding。状态、测试结果和生效时间是可变运行态，不混入配置哈希。
- 参数携带 `schema_version=1`，按用途执行严格校验、拒绝未知字段。保留当前向量 `encoding_format`、`max_concurrency`、`max_attempts`、`max_input_tokens`、`batch_token_budget`、`vector_text_version` 契约与范围，不因下列摘要省略而删除。
- `parameters` (JSONB) 采用版本化强类型校验：
  - **题目向量参数 (`QuestionEmbeddingParameters`)**：
    - `dimension` (int, 固定 1024): 必须与当前 pgvector 存储完全匹配，不允许任意自定义维度。
    - `batch_size` (int, 1~64, 默认 16).
    - `timeout_seconds` (int, 1~300, 默认 30).
    - `api_path` (str, 默认 `/embeddings`).
  - **切题大模型参数 (`LlmAnalyzerParameters`)**：
    - `temperature` (float, 0.0~2.0, 默认 0.1).
    - `max_tokens` (int, 256~16384, 默认 4096).
    - `timeout_seconds` (int, 5~120, 默认 30).
    - `response_format` (dict, 默认 `{"type": "json_object"}`).
    - 备用不存于自由 JSONB：使用 `model_binding_fallbacks`（binding_id 唯一外键、provider_revision_id 外键、model_name、强类型 parameters、prompt_version、output_schema_version、approved_by/at）。仅 analyzer 允许一个备用，禁止备用递归；主备 Schema 能力必须通过真实探针验证，并记录向备用服务商发送数据的管理员授权。
    - `response_format` 不是任意透传字典：按适配器支持的格式联合类型验证；不支持的 temperature/输出参数返回能力错误，不静默忽略。auditor 使用独立类型校验并禁止备用字段。
  - **非向量用途的命名空间隔离**：
    - `llm_analyzer`、`llm_auditor`、`mineru_ocr` 的 `embedding_version` 统一存入固定的虚拟标记 `none:{purpose}:{id}`，不参与题目向量表分区与外键检索。
    - 这是兼容非空字段的过渡标记，不是安全隔离。所有向量写入/查询入口必须检查 purpose、trusted 命名空间及 dimension；数据库 CHECK 限制用途与标记匹配。不得给非向量用途创建重建或清理任务。

#### (2) `model_providers` 与 `model_provider_revisions`
- 沿用现有的 `provider_type`（现有代码已支持）、`display_name`、`api_base_url`、`api_key_ciphertext`、`api_key_mask`。
- 探测状态与延迟指标作为**运行态指标**独立存储或通过轻量缓存记录：
  - `last_status`: `healthy` | `degraded` | `unreachable` | `untested`
  - `last_latency_ms`: 最近一次探测的网络往返耗时（毫秒）。
  - `last_connection_tested_at`: 探测时间。
- **不可变配置与密钥轮转边界**：
  - 配置不可变：URL、名称、参数一旦生成不可修改；修改通过生成新的 revision 实现。
  - 密钥轮转：替换密钥生成新 revision，旧密文根据 `MODEL_SECRET_ENCRYPTION_KEY` 支持多代秘钥安全解密，已撤销的密钥永久失效。
  - 区分供应商凭据轮换与 Fernet 主密钥重包裹：后者不改变配置语义/hash，需独立审计。多代解密不是使用授权；revision 的 `revoked_at` 为独立安全状态，所有旧任务调用均检查。撤销不可通过回滚清除。
  - 使用末四位掩码，短密钥不展示末位；任何响应/审计不含明文或密文。主密钥由部署密钥管理提供，不入库、不入仓库；轮换先验证历史数据和备份可恢复再移除旧主密钥。解密失败安全报错。
  - 被绑定、备用或任务引用的 revision/服务商使用 RESTRICT 删除保护，迁移修正现有 revision 的 CASCADE 删除行为；历史审计只保留脱敏元数据，不无限保留可用凭据。

#### (3) 最小新增控制与引用数据

- `model_purpose_controls`：purpose 主键、mode（legacy/managed/disabled）、active_binding_id（RESTRICT）、generation（非负 BIGINT）、updated_by/at。用途控制是权威指针；和 binding.status 同事务更新，提交前验证一致。managed 正常运行要求有 active；异常缺失拒绝调用，不推断为 legacy。
- `model_binding_references`：binding_id（RESTRICT）、owner_type、owner_id、execution_token、expires_at（持久任务为空）、released_at，唯一约束防止重复登记。快照 JSON 仅保存非敏感配置与 revision ID，不保存解密密钥。
- 向量 `vector_storage_state=available/cleaning/cleaned` 与 binding.status 分离；图中 cleaning/cleaned 仅描述存储子状态，不添加到通用绑定状态枚举。
- 单调 `question_corpus_revision` 在正式题新增/正文修改/删除时与写入同事务递增，用于锁外审核结果的发布复核。策略更新与发布复核须使用一致锁协议，禁止复用失效审核结果。
- 诊断预算增加按日/主体的计数行与以 attempt_id 唯一的预留账本（仅元数据），用于 §4.4 的持久化预算，不实现商业计费系统。
- 上述控制、引用、备用和预算数据均为本版拟实施迁移，不是现有仓库事实；迁移先回填和校验再加约束，不编造历史 provider revision。

### 3.3 正式导入的规则 / LLM 双策略切题

#### 1. 策略选择、权限与兼容

- `split_strategy` 为 `rule | llm`，首次导入与新建 reparse/resplit 任务未传时默认 rule；UI 每次明确显示所选值，不记忆上次 LLM 选择导致下一次隐式计费。`retry` 不是新任务，始终沿用原策略和快照。
- 普通登录用户继续按原权限使用 rule；首版仅管理员可显式选择 llm，服务端验证权限与 `llm_cost_acknowledged=true`。模型配置仍只允许管理员管理。批次授权包含该批次上限内的新试卷，不突破现有组卷网发现/试卷数限制。
- llm 必须存在已通过生产切题 Schema 探针的 managed active analyzer，不接受请求指定 URL、密钥或 draft binding，也不从 env 临时创建隐式 LLM 绑定；缺配置、禁用、能力不匹配在创建任务/付费 OCR 前报错。legacy LLM 客户端兼容不等于正式切题可跳过此准入。
- `ImportBatch.input_payload.split_config` 保存批次策略、analyzer 快照及预算；批次创建即冻结并登记引用，后续发现的子任务复制相同快照，不随中途切模漂移。发现结束且子任务均有独立引用后可释放批次引用；子任务 failed 重试引用按 §3.1 保留。
- 单 PDF 和重新处理在新任务创建事务冻结 `stage_inputs.split_config`：strategy、binding/config_version/provider revisions、Prompt/Schema/chunker 版本、预算上限、授权人/时间；LLM 主备同时冻结。策略字段与输入 artifact hash 是结果复用键的一部分。
- 重复上传/已存在试卷沿用当前去重跳过行为，不能因换策略绕过去重重新付费；响应显示实际策略与 `duplicate=true`，需要切模重跑必须显式创建 resplit。新 resplit 复用已验证的同一试卷 MinerU 产物，新 reparse 仍走既有 OCR 流程；二者均保留旧结果。

#### 2. 流水线与可追踪来源

```text
准备 PDF → MinerU 已验证产物 → splitting 分派
                                ├─ rule：现有规则切题
                                └─ llm：冻结快照 → 编号原文单元/分窗 → 边界识别 → 来源/覆盖校验
                               两分支 → 一次性提交候选集合 → embedding → 去重/审核分流
```

- 沿用 `ImportJobStage.splitting`，不增加第二套导入状态机。任务阶段开始短事务领取 execution token/lease 后提交，再读取 artifact 和调用 HTTP；写回重新校验 token、取消状态、输入 hash 与快照。调度器不在同一长数据库事务里运行多个分窗。
- 服务端为不可变 MinerU Markdown 建立 `source-unit-v1` 索引：保留原始字符偏移的行/段单元，不改写原文；每单元有 source_unit_id、半开区间 `[start,end)`、可验证的 block/page/本地图片 artifact 映射。页码/块映射不确定时明确为空或质量告警，不接受模型生成的位置作为事实。
- `production-split-v1` 输出包含 `questions/shared_contexts/excluded_ranges/unmatched_answer_ranges`。questions 项具有局部唯一 id、可空 question_no、stem_range、可空 answer_range/solution_range、shared_context_ids 和 complete 标记。range 为 `start_unit_id/start_offset/end_unit_id/end_offset`，offset 按原始 Unicode 码点计数且整体为半开区间，支持同一行含多题；必须从索引重建非空原文。excluded reason 限 `header/footer/instruction/unclassified`，unclassified 与未匹配答案必须显式展示。所有 ID/offset 必须属于可见窗口且合法，拒绝多余字段；模型不输出需要信任的 HTML、URL、页码或自由补写正文。
- 服务端从原文区间构建 stem/options/formulas/answer/solution，复用现有 normalization、fingerprint 与图片白名单；主体区间换算为既有 `markdown_span`，共享材料/分离答案另存 `split_evidence.source_ranges`，不得以一个伪连续 span 覆盖无关正文。图片只引用已验证同任务 artifact，不下载模型返回 URL。
- 原文覆盖检查按字符区间而非仅 unit 数量执行：题目、答案、共享材料和非题目区间必须完整解释非空原文，禁止交叉/越界/重复占有；共享材料本身仅占有一次，通过 ID 关联多题。分离答案区必须有唯一原文题号关联，否则保留未匹配证据并强制复核，不猜配。
- 结构覆盖不等于语义无遗漏。保留所有被标注为非题目的原文区间供审阅，并对 LLM 候选统一设置 `hard_gate_failed=true`、`hard_gate_reasons += llm_split_requires_review`；此保护优先于自动重复/关联分支，未人工确认前只给相似题建议，不自动关联或入库。零题目、未完整题目或无法形成合法覆盖则整个 splitting 失败，不以空成功跳过试卷。

#### 3. 长卷分窗与完整性

- 只接收已校验 Markdown/content-list，不直接发送 PDF 二进制或本地图片。默认每个窗口总输入不超过 8192 Token（含系统指令、编号单元和重叠上下文），max output 4096；实际值取冻结绑定/供应商限制与部署上限的交集，不支持约束的模型禁止正式切题。
- 按 source unit 顺序生成确定性窗口，正文目标不超过 5000 Token，前后邻接上下文合计最多 1000 Token，其余留给元信息；超过总预算则收缩正文。每题由起始地址所在核心窗口负责；合并时丢弃其他窗口仅为上下文重复报告的同源区间，若边界结论冲突则失败，不靠文本相似度合并题目。
- 跨界题目若在可见上下文内不能闭合，只允许一次受限重新规划：扩大该边界窗口、减少其他正文，仍不得超过冻结输入/输出上限；新边界窗口有独立 hash，但计入同一任务预算。仍不完整或单原文单元超限则 `SPLIT_BOUNDARY_UNRESOLVED` / `SPLIT_INPUT_TOO_LARGE`，显式失败，不截断题目、不自动改 rule。
- 默认每任务最多 20 个窗口请求单元（包括边界重新规划），最多 500 题；相同快照/input hash/window hash/Schema 的成功窗口可复用。模型输出重复题号不能据此合并，不同题目以原文边界辨识。全卷校验成功前，不向业务候选集合写入部分结果。

#### 4. 执行预算、恢复与结果落盘

- 正式切题使用独立 `production_split` 许可池（全部署默认 2 个在途逻辑调用、单任务串行窗口），不占诊断 3 并发池。并发许可丢失停止后续请求；一次窗口调用及其重试/备用共享最多 3 次出站、总 deadline 60 秒或绑定更小超时。
- 复用持久预算算法但区分 budget_scope：默认每任务 100,000、每批次 300,000、每提交者每日 500,000、全部署每日 2,000,000 计量 Token 单位。预留锁顺序为日期全局→提交者→batch→job；主/重试/备用/边界重规划均累计，未知用量不退还。首版 UI 不允许提升部署预算。
- 全任务累计执行窗口时间上限默认 15 分钟、每窗口最多 3 次实际出站，重投递/人工 retry 不清零 attempts_used、consumed_units 或累计执行时间。瞬时故障且仍有剩余额度才可 retry；预算/边界/Schema 失败返回不可自动重试错误，重新授权并创建新任务才可重新规划。
- 同一窗口收到合法结果后，在检查 execution token 的事务内保存窗口检查点；在未知上游结果的崩溃窗口，记录 unknown 并保留已预留预算，重跑必须计为新的实际尝试，不能宣称 exactly-once 计费。
- 新增 `import_split_windows` 保存 job/window hash、执行 token、状态、attempts_used、消耗及受控结果 artifact ID；候选结果文件通过现有 File/ProcessingArtifact 存储，仅保存校验后的边界 JSON（不保存原始模型响应和思维过程），与源文件同访问权限、校验和、删除/引用保护。日志/审计仍仅元数据；“沙盒不落盘”不禁止正式业务按既有机制保存题目和证据。
- 全部窗口合并通过后，在一个短事务原子提交该次候选集合、split_evidence/splitting_metrics、artifact 版本和 stage 状态；保持原 `_assert_current` 等效保护，不覆盖旧任务历史候选。失败/取消不进入 embedding；成功恢复不会重复创建候选。
- 明确区分：切题策略不自动互换；绑定级 LLM 主备仍按 §4.3、事先授权且相同生产 Schema 执行，并记录窗口实际 revision。LLM 输出校验错误不触发模型备用，也不绕过人工审核。

#### 5. 产品呈现与验收

- 新建导入、reparse/resplit 对话框默认 rule，管理员可选择 llm；展示冻结前的当前 analyzer、计量上限、正文将发送至批准主备服务商的说明并要求勾选费用确认。提交时若展示的 generation 已变化，返回 409，刷新后重新确认，不悄悄换目标。
- 时间线展示策略、绑定版本、已验证窗口/总窗口、消耗/上限及是否有备用尝试；进度以已验证窗口计算，不以 HTTP 200 计成功。普通查看者只见业务摘要，不获得服务商密钥或内部地址。
- 审核工作台展示 LLM 来源标记、原卷/原文区间、未匹配答案与非题目区间；重用既有来源查看授权。正常数学公式与来源图片必须通过受限渲染，不新增原始 HTML 通道。
- 验收至少包含无题号、多栏 OCR 文本、跨窗口长题、共享题干、分离答案、公式/本地图片、遗漏/重复区间、截断、取消/崩溃恢复、批次中途切模、预算耗尽和重复上传改策略。未达到覆盖/审核保护的实现不得开放正式 llm 选项。

---

## 4. 后端 API 契约与出站安全规格

设置、探针及沙盒接口位于 `/api/v1/settings` 下，强制校验 `require_admin`。§4.2(4) 正式导入扩展保留 `/api/v1/imports` 及既有登录/对象权限，额外对 llm 策略执行管理员和费用授权校验，不把普通 rule 导入改成管理员专用。

### 4.1 出站网络策略 (Outbound Security Policy)
1. **公网 SaaS 网关 (Public SaaS Gateway)**：
   - 仅放行标准 HTTPS 协议（443 端口），拒绝明文 HTTP。
   - 解析目标 Hostname，使用受信任解析器；校验全部 A/AAAA 结果为公网可路由地址。不能把“Global Unicast”当作公网充分条件；拒绝非 global、私网、回环、链路本地、组播、保留、未指定、共享地址空间，并规范化检查 IPv4-mapped IPv6；未支持的地址转换机制默认拒绝。
   - 严厉拦截回环 (`127.0.0.0/8`, `::1`)、私网 (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`)、链路本地与云厂商元数据地址 (`169.254.169.254`)。
   - 禁用所有 HTTP 重定向、`trust_env=False`；连接只能使用已校验 IP，不允许 HTTP 库再次自行解析。保持原 hostname 的 Host/SNI 与证书校验，不能把 URL 换成 IP 后关闭 TLS 验证。
2. **受限内网白名单策略 (Allowlisted Intranet Gateway)**：
   - `MATH_AGENT_INTRANET_ALLOWLIST` 使用结构化 JSON 目标清单，每项明确 `target_id/scheme/hostname/port/base_path/allowed_operations/resolver/allowed_addresses`。允许无凭据目标须显式 `auth_mode=none`；公网上游不允许以此模式绕过身份配置。
   - 前端与写入 API 只接受 `target_id`；不接受 URL/IP/端口覆盖。后端在每次调用时重新校验部署目标仍存在。白名单仅部署方可修改，修改后清空关联连接池；客户端绕过 UI 提交任意目标仍返回 422。
   - `allowed_addresses` 是部署方给出的精确 IP 或专用服务网络范围，不允许 0.0.0.0/0、::/0 等泛化目标。主机名准入与解析地址约束须同时满足；即使 DNS 名称合法，也不能接受解析到元数据或无关网络的结果。禁止通配主机名、后缀匹配及跨服务共享别名；专用网络不接入不可信容器。
   - Compose 服务名使用容器网络解析器，不使用公网 DoH；新建连接时重解析、校验并固定该次连接 IP。连接池最大寿命默认 60 秒，换 IP 时关闭失败旧连接并在预算内重新解析，不永久保存启动时 IP。容器服务身份依赖部署网络信任；不可信网络须加 TLS 身份校验/认证，DNS 固定本身不认证服务。
   - 宿主 Python 使用宿主 loopback；容器 loopback 只指向容器自身。`host.docker.internal` 必须由部署方单独登记并通过 API/Worker 两侧启动自检，不默认放行整个宿主。internal network 并不自动授权出站；同时访问公网的进程须有明确网络出口。
3. **统一 URL/操作约束**：
   - 只允许适配器枚举的相对路径和 HTTP 方法。拒绝绝对 URL、`//` authority、userinfo、fragment、路径穿越及其编码变体；拼接后重新校验 scheme/host/port/base_path 未逃逸。`api_path` 不是任意 URL 转发器。
   - 模型发现、探针、Embedding、LLM 主备、legacy 调用全部经过同一准入和出站控制。响应流按解压后字节计数，默认最多 1 MiB；DNS/连接/读写/退避计入同一 deadline。
   - MinerU 本期不新增下载代理；已有 OCR 下载路径不得因模型中心绕过安全校验。后续开放下载时必须对结果 URL 独立准入，禁止转发服务商密钥给不同 origin。

---

### 4.2 接口详细设计与契约

#### (1) 服务商可用模型发现 API
- `GET /api/v1/settings/model-providers/{provider_id}/models`
  - **逻辑说明**：通过安全网关代理调用服务商的 `/v1/models` 端点，提取模型列表。带 5 分钟服务端缓存（Cache Key 绑定 `provider_id + revision_id`）。
  - **降级保护**：404、429、5xx、超时或发现权限错误时，优先展示同一 revision 最近成功缓存（最多陈旧 24 小时），否则静态预设；无预设则空列表并允许手动填写模型名。`source=remote_api/stale_cache/preset`，返回 `is_fallback`、安全枚举 `fallback_reason`、`stale`、`fetched_at`（预设为 null）与 `revision_id`。禁用/撤销或出站安全拒绝返回错误，不包装成成功降级。
  - 能力无法确认时 `type=unknown`，不能根据名字推断 Embedding/Chat；`/models` 成功不等于推理权限或模型健康。列表仅供参考，启用仍需真实探针。
  - 每个 revision 使用 single-flight 防缓存击穿；失败负缓存 30 秒且受 §4.4 限额控制。发现 403 仅影响 discovery 操作；确认凭据失效的 401 依 §4.3 处理，UI 保留鉴权错误，不能以预设列表掩盖。
  - **响应契约**：
    ```json
    {
      "provider_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "models": [
        { "id": "BAAI/bge-m3", "type": "embedding" },
        { "id": "deepseek-ai/DeepSeek-V3", "type": "chat" }
      ],
      "source": "remote_api",
      "is_fallback": false,
      "fallback_reason": null,
      "stale": false,
      "revision_id": "3fa85f64-5717-4562-b3fc-2c963f66afa7",
      "fetched_at": "2026-09-07T14:30:00Z"
    }
    ```

#### (2) Playground 在线向量相似度比对 API
- `POST /api/v1/settings/playground/embedding-similarity`
  - **安全防护**：
    - 单 IP/管理员限流：每分钟最多 20 次请求。
    - 全局并发上限：最多允许 3 个 Playground 请求并发执行，避免挤占生产题库解析容量。
    - 字符数限制：`text_a` 和 `text_b` 每段严格限制在 1 ~ 4000 字符内。
    - 超时限制：整体请求超时 15 秒。
  - **请求契约**：
    ```json
    {
      "binding_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "text_a": "已知角 $\\alpha$ 的终边经过点 $P(-1, 2)$，则 $\\sin \\alpha + \\cos \\alpha$ 的值为...",
      "text_b": "在平面直角坐标系中，角 $\\alpha$ 的终边过点 $(-1, 2)$，求 $\\sin \\alpha + \\cos \\alpha$..."
    }
    ```
  - **响应契约（正确解释业务阈值）**：
    ```json
    {
      "binding_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "model_name": "BAAI/bge-m3",
      "config_version": 3,
      "policy_version": 5,
      "evaluation_only": true,
      "similarity": 0.942,
      "decision": "similar_candidate",
      "thresholds": {
        "similar_candidate": 0.92,
        "auto_duplicate": 0.98
      },
      "dimensions": 1024,
      "duration_ms": 164,
      "is_calibrated": false,
      "notice": "两个样本达到建议复核阈值；未写入复核队列。此模型版本尚无阈值校准记录。"
    }
    ```
  - **业务阈值判定规则**：
    - 阈值来自请求开始时同一 `policy_version`，默认值仅用于示例，区间与文案不得硬编码。使用未四舍五入分数比较。
    - `similarity >= auto_duplicate_threshold`：`decision = "auto_duplicate"`，仅表示达到自动重复阈值，**不入库、不去重、不创建审核任务**。
    - `similar_candidate_threshold <= similarity < auto_duplicate_threshold`：`decision = "similar_candidate"`，仅表示建议复核这两个样本。
    - `similarity < similar_candidate_threshold`：`decision = "below_candidate_threshold"`，仅表示两个样本未达候选阈值，不证明整库无重复。
    - 使用指定 binding（含草稿）的 revision 与生产相同文本预处理；校验 purpose、1024 维、有限数值、非零范数及响应条数。无效向量不返回分数。
    - `is_calibrated=true` 仅当存在匹配 binding 配置哈希、文本处理版本、策略版本和评测集版本的审核记录；响应附 calibration_id。新模型默认 false，不从旧模型继承校准结论。

#### (3) Playground 大模型结构化切题测试 API
- `POST /api/v1/settings/playground/llm-test`
  - **安全防护**：
    - 输入上限：试卷文本上限 8000 字符。
    - 预算上限：`max_tokens` 最大限制 2048，单次请求超时 30 秒。
    - 纯沙盒运行：不写入任何试卷或题目数据库表，不调用任何本地外部工具。
  - **请求契约**：
    ```json
    {
      "binding_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "content": "1. 已知集合 A = {x | x^2 - 2x = 0}，则集合 A 的子集个数为（ ）\nA. 1   B. 2   C. 4   D. 8\n【解析】解得 x=0 或 2...",
      "mode": "split"
    }
    ```
  - **响应契约**：
    ```json
    {
      "output": "{\"questions\": []}",
      "parsed_json": { "questions": [] },
      "json_valid": true,
      "schema_valid": false,
      "tokens_used": 340,
      "duration_ms": 780
    }
    ```
  - 仅允许 analyzer binding 与 `mode=split`；返回 binding/revision/config_version、prompt_version、output_schema_version 与 evaluation_only。即时调参先生成不可变草稿，不能绕过绑定直接提交服务商地址或模型。
  - 使用与 §3.3 相同的 source-unit 索引、`production-split-v1` 边界 Schema 和来源验证，在内存里将输入当作单窗口；`parsed_json.questions` 是服务端按原文重建的预览结果，不直接信任模型重写正文。无 PDF 时 page/block 映射明确为空。沙盒仍受 2048 输出/30 秒硬上限，不能以正式切题分窗或预算绕过；超限提示使用受控正式导入。
  - JSON 可解析不等于 Schema 合格；另返 `schema_valid` 与安全校验错误。输出截断返回 `OUTPUT_TRUNCATED`，保留受限预览但不显示测试成功。MVP 沙盒不启用备用，保证测的是选定配置。

---

#### (4) 正式导入切题策略 API

- `GET /api/v1/imports/split-options`：管理员获得 `rule/llm` 可用状态、analyzer 展示名/generation、预算上限及主备服务商展示名；普通用户仅返回 rule。此接口不返回设置中心详细版本/密钥，不做付费探针。
- `POST /api/v1/imports/file`（multipart）、`POST /api/v1/imports/zjw-batches`（JSON）和 `POST /api/v1/imports/{job_id}/reprocess`（JSON）均增加 `split_strategy`（默认 rule）、`llm_cost_acknowledged`（默认 false）、`expected_analyzer_generation`（llm 必填）。rule 允许默认 false/null，但携带 true 的费用授权或非空 analyzer generation 则拒绝，避免含糊的授权。
- llm 参数权限不足返回 403；未配置/禁用/不支持生产 Schema 返回 409 `LLM_SPLIT_UNAVAILABLE`；generation 冲突返回 409 `VERSION_CONFLICT`；费用确认缺失返回 422。授权与配置检查在事务创建 batch/job 前完成，不留下半成品任务。
- 任务/批次响应补充实际 `split_strategy`、脱敏 `split_model`、快照版本和 `split_usage` 摘要；旧字段及重复导入 200/新建 202 语义保持。旧任务缺 split_config 按 rule 解释，显式 llm 却缺 snapshot 必须失败，不能默认回落 rule。
- `retry` 不接受新策略；改策略走 reprocess 新建任务。重处理所选 artifact 必须属于同一试卷且版本/校验和有效；未经身份及同试卷验证不可引用他人 artifact。不存在按任意 artifact/URL 直接调用模型的入口。

### 4.3 故障降级与容灾规范 (Failover Contract)

针对外部服务商故障，建立严格分类的容灾契约：

| 异常分类 | HTTP 状态 / 特征 | 重试策略 | 是否触发备用降级 (Fallback) | 审计与告警行为 |
| :--- | :--- | :--- | :--- | :--- |
| **速率受限 (429)** | 临时速率限制 | 读取 `Retry-After`，带抖动指数退避最多 2 次 | 是（仅限生产 LLM Analyzer，需授权） | 记录调用尝试与等待时间；余额耗尽不立即重试 |
| **网络超时 (Timeout)** | Connect/Read 超时 | 最多重试 1 次（总时间在预算内） | 是（仅限 LLM Analyzer） | 超时不代表未计费，记录可能重复消耗 |
| **鉴权/密钥失效** | HTTP 401 / 403 | **绝不重试** | **否** | 凭据失效 401 阻断该 credential revision；403 只阻断对应操作/模型，不能熔断整个服务商 |
| **证书/SSL 异常** | TLS Handshake Failure | **绝不重试**，严禁关闭证书校验 | **否** | 记录证书配置错误 |
| **上游暂时故障** | HTTP 5xx | 预算内最多重试 1 次 | 仅生产 Analyzer 可用批准备用 | 记录实际目标与错误分类 |
| **参数/输出错误** | 400/422、无效维度、Schema 不符 | 不自动重试 | 否 | 草稿不进入 ready，任务返回明确错误 |
| **向量服务异常** | Embedding 暂时网络/429/5xx | 服从上方具体分类，总计最多 3 次尝试 | **严禁降级到其他向量模型** | 保持原有命名空间；预算耗尽停止本次执行并告警 |

> [!CAUTION]
> **绝对禁止静默切换向量模型**：题目向量计算绝不能在同一向量命名空间内静默切换到另一个模型，否则会造成不同模型产出的向量混入同一检索空间，破坏题库去重和相似检索准确性。

- 规则优先级：禁用/撤销/出站安全拒绝 → 鉴权/TLS → 参数/Schema → 临时故障；向量通用行不覆盖不可重试规则。
- 一个逻辑调用共享总 deadline 和最多 3 次出站尝试（含主、重试、备用）；备用最多一次且不递归，可用次数不足时不执行。`Retry-After` 支持秒数和 HTTP-date，不得早于服务商要求再次请求同一目标；等待超出剩余预算则停止或在授权及预算内选择备用。
- 熔断状态与展示用 last_status 分离，key 为 revision + operation + model（凭据级 401 可覆盖同凭据操作）。旧 revision 的迟到错误不得污染新 revision。暂时故障连续 5 次后开路 30 秒，half-open 仅允许一个探针；401/403 仅显式重测成功或新配置恢复，TLS 修复后受控重测，不自动关闭验证。
- 客户端超时不保证供应商取消，可能产生费用。逻辑调用与 attempt 分开计量；异步任务恢复有累计次数上限（默认 3 次执行）并保留 attempts_used，不能借 Celery 重试无限重置预算。

### 4.4 统一限额、错误与审计契约

- 所有 Playground、草稿/服务商探针和模型发现的真实上游调用共享诊断限额：每管理员及可信客户端 IP 各 20 次/分钟，全部署最多 3 个逻辑调用并发。缓存命中不占上游许可但仍受 API 频率限制。不得信任任意 X-Forwarded-For，只接受已配置代理。
- 使用 Redis 原子计数/带 owner token 的许可租约；租约覆盖总 deadline 并续约，丢失许可立即停止后续尝试。许可池与生产隔离，禁止进程内 semaphore 冒充全局限制；无法确认限额状态返回 503，不能放行。对供应商已受理但无法取消的请求仅保证本系统不继续发起，不能承诺上游立即释放资源。
- 日预算按 UTC 日期、每管理员 100,000、全局 500,000 个保守计量 Token 单位默认限制，均可由部署方下调；主/备用/重试均计入。PostgreSQL 预算账本为权威值，事务按“当日全局 → 管理员”顺序锁计数行，以 attempt_id 幂等预留输入加最大输出，提交后才出站；结束按用量幂等结算，用量缺失或超时不退还该次预留。崩溃后未知尝试不自动重发或释放预算。数据库不可用 fail closed，Redis 重启不重置当日预算。定价未知不展示虚假的费用精确值。
- 字符限制之外，按适配器 tokenizer 验证输入上限（默认向量双文本合计 8192、LLM 含系统 Prompt 合计 8192 Token）；无可靠 tokenizer 使用 UTF-8 字节数作保守计量并标注估算。输出 2048 为 LLM 诊断硬上限，适配器无法约束其计费输出时不开放沙盒。HTTP 请求体最多 64 KiB，响应解压后最多 1 MiB；不得静默截断输入。
- 向量总 deadline 15 秒、LLM 30 秒、探针/发现 10 秒，包含准入、DNS、等待、读写与退避；许可不可用直接 429，不无限排队。限额 Redis 操作均有短超时。
- 统一错误对象为 `{code, message, retryable, retry_after_ms, request_id}`；message 使用本地安全文案。422 表示参数/能力不匹配，409 表示版本/快照冲突，429 表示限额，503 表示准入依赖不可用，502/504 表示上游异常/超时。不得透传原始供应商响应或 URL 查询参数。
- 仅保留调用元数据：逻辑 request/attempt ID、用途、binding/revision、实际模型、降级原因、状态分类、耗时和用量。不得在应用日志、Celery、APM、代理、错误响应或审计中记录输入/输出正文、请求体、密钥及密文；关闭 SDK body 调试日志，校验错误移除 input 值。沙盒正文只保留在请求内存，不写缓存、localStorage 或任务结果后端。
- 诊断尝试明细默认保留 30 天，聚合及配置变更审计默认 365 天，由部署策略调整；审计配置只含脱敏差异。配置变更与审计事件同事务写入；应用角色禁止修改/删除审计，保留清理由受控维护角色执行。

---

## 5. 前端交互、界面状态与安全规格

页面入口：`/settings/models`，基于已确认的 [交互原型](file:///Users/mac/.gemini/antigravity/brain/8800af2e-abcc-4d8a-8290-e080432ab1ed/model_settings_redesign_prototype.html) 规范实施。

### 5.1 全局组件架构树

```text
ModelServiceSettings (页面根组件，负责统一加载 Providers 与 Bindings)
├── KpiSummaryHeader (展示服务商在线数、生效向量模型、切题大模型、今日调用概览)
└── TabsContainer (导航切换)
    ├── PurposesTab (模型用途矩阵卡片 2×2)
    │   ├── PurposeCard (Embedding / LLM Analyzer / LLM Auditor / MinerU)
    │   ├── RebuildProgressBanner (向量全量重建百分比进度条与状态)
    │   └── DraftConfigDrawer (配置新版本抽屉，联动已发现可用模型下拉)
    ├── ProvidersTab (服务商连接管理)
    │   ├── ProviderCardList (展示延迟微章、模型探索、换密钥入口)
    │   ├── AddProviderModal (支持硅基流动、DeepSeek、阿里百炼等预设模版切换)
    │   └── ModelDiscoveryModal (展示在线拉取或预设支持的模型列表)
    ├── PlaygroundTab (在线调试沙盒)
    │   ├── ModeSwitch (向量比对测试 vs 大模型切题测试)
    │   ├── EmbeddingSimilarityTester (例题载入、双文本输入、计算、业务决策徽章)
    │   └── LlmSplitTester (文本输入、切题提取、JSON 树解析、KaTeX 公式渲染)
    └── MetricsAndAuditTab (调用监控与审计)
        ├── MetricsKpiGrid (各用途 Token 消耗、延迟、成功率)
        ├── RealtimeLogTable (实时调用流水，仅展示元数据)
        └── ImmutableAuditList (不可变配置版本流转快照)
```

---

### 5.2 前端渲染防护 (XSS Sanitization)

- 固定管线：禁用原始 HTML 的 Markdown 解析 → 受限数学渲染（KaTeX `trust=false`、`maxExpand=100`、`maxSize=10`）→ 对最终 HTML/MathML 使用固定版本 DOMPurify 和显式 allowlist → 插入 DOM。最终净化之后不再运行会生成 HTML 的插件；不得只净化原始输入。allowlist 必须通过公式显示与 XSS 双向回归测试，不能简单放行全部 style/MathML 属性。
- 禁止 script、iframe、事件属性、危险 URL、远程图片和 SVG；仅允许经校验的 https 链接并设置 `rel=noopener noreferrer`。不自动获取模型输出 URL；CSP 作为纵深防御，不替代净化。
- 限制渲染节点 5000、嵌套深度 32、单公式 2000 字符；超限展示转义纯文本。不得保存跨请求共享宏；JSON 树使用文本节点展示值，不作为 HTML 插入。

### 5.3 信息层级与可用性

- 用途卡按“当前生效 → 待生效/重建状态 → 最近探测时间与操作”排序；MinerU 显示“部署配置，只读”，隐藏配置/启用按钮。
- 测活延迟标记 operation、revision 与时间，仅代表一次诊断调用，不称为所有模型在线。手动模型名不等于已验证能力。
- Playground 所有结果显示“仅试算，未修改题库”，阈值来自响应；未校准显示警告。公式加载失败回退纯文本，不阻止查看安全错误。

---

## 6. 反馈文案与状态矩阵

| 场景 | 状态 | 页面反馈文案 / 提示 | 交互动作 |
| :--- | :--- | :--- | :--- |
| **服务商测活** | 成功 | `服务商连接正常，网络往返延迟 {ms}ms。` | 绿色微章更新，记录测试时间 |
| **服务商测活** | 失败 | `连接失败：无法访问目标地址或 API Key 无效 ({error})` | 红色告警条，保留当前输入 |
| **拉取模型列表** | 成功 | `已获取服务商在线支持的 {count} 个模型。` | 下拉框展开并标注模型类型 |
| **拉取模型列表** | 降级 | `无法从服务商接口拉取模型，已展示常用预设列表供参考。` | 提示黄色小标，允许手动输入 |
| **向量试算** | 建议复核 | `两个样本相似度 {score}，处于 [{candidate_threshold}, {auto_threshold})，仅建议复核，未写入队列。` | 琥珀色微章 |
| **向量试算** | 达到自动重复阈值 | `两个样本相似度 {score} ≥ {auto_threshold}，仅试算，未执行去重。` | 中性结果徽章，不显示已入库 |
| **向量试算** | 未达候选阈值 | `两个样本相似度 {score} < {candidate_threshold}，不代表整库无重复。` | 灰色微章 |
| **模型草稿保存** | 成功 | `配置草稿已保存，请在启用前先进行单测验证。` | 状态变为“草稿待启用” |
| **向量版本启用** | 重建中 | `新向量配置已就绪，正在全量重建索引 ({percent}%)，当前检索仍使用原版本。` | 进度条实时轮询展示 |
| **向量版本启用** | 完成 | `向量索引重建已完成，新配置已原子生效。` | 弹出成功 Toast，刷新视图 |
| **旧向量清理** | 成功 | `已归档版本的向量数据已安全清理。` | 移除清理按钮 |
| **旧向量清理** | 被引用 | `该版本仍有任务/检索引用或处于保留期，暂不可清理。` | 展示脱敏引用摘要，不自动结束任务 |
| **任务恢复** | 快照过期 | `原向量空间已清理，无法继续原任务。可按当前配置新建重跑任务。` | 显式确认重跑，不自动切模 |
| **用途禁用** | 成功 | `已阻止后续准入；已准入的请求可能仍在执行并产生费用。` | 展示在途提示 |
| **限额不足** | 429 | `诊断频率、并发或日预算已达上限，请稍后重试。` | 展示安全的重试时间 |
| **正式 LLM 切题** | 进行中 | `LLM 切题：已验证 {completed}/{total} 个窗口，累计用量 {used}/{limit}。` | 显示快照版本与取消入口 |
| **正式 LLM 切题** | 校验失败 | `切题结果未通过来源或完整性校验，未提交部分候选。可检查原文后新建切题任务。` | 不自动换规则或模型 |
| **正式 LLM 切题** | 成功 | `切题完成，已进入向量化与人工审核流程。` | 不显示自动入库完成 |

---

## 7. 向后兼容性与迁移实施保障

### 7.1 显式来源与禁用前置 (Configuration Resolution)

不是“Active > env > disabled”优先级链，而是以下互斥决策：

1. 主库控制行读取失败 → `503 CONFIG_UNAVAILABLE`；禁止把异常当作无配置。
2. `mode=disabled` → `CONFIG_DISABLED`，阻止主、备用和历史任务的新出站准入。
3. `mode=managed` → 必须存在匹配的 active binding，且绑定/服务商/凭据可用；否则明确错误，绝不回退环境配置。
4. 仅 `mode=legacy` 可调用现有环境配置解析器。控制行缺失不是 legacy，由部署迁移显式初始化；历史纳管用途不因 active 被归档自动恢复 legacy。
5. 禁用具体服务商/绑定也阻止其旧快照；不自动选备用绕过管理员禁用。若要改用其他目标，管理员需启用已验证新配置。

环境变量只由既有配置层读取指定调用字段，不新增任意 `.env` 文件读取、浏览或返回接口，密钥只在准入通过后交给匹配目标的适配器。迁移保留角色独立 URL/密钥整体选择与显式 0 参数语义，禁止把共享密钥发给角色独立地址。

### 7.2 API 路由向后兼容
- 保留旧路径 `/api/v1/settings/model-bindings/question-embedding/drafts` 作为内部别名，映射至 `/model-bindings/question_embedding/drafts`，避免旧自动化脚本或存量前端组件 404。
- 测试接口保留旧 `version` 校验（目标 config_version），与用途 generation 不混用。旧启用请求仅带 version 时，在服务端锁定用途控制行后执行串行化启用；保证安全单活但不伪称具备客户端 CAS。新前端必须发送 expected_generation/expected_active_binding_id，旧调用返回弃用提示且不得绕过 ready 校验。
- 向量启用继续返回 202 与既有 activated/rebuild 字段；补充 generation 不删除原字段。LLM 启用返回 200 与实际 generation。别名路由共享权限、验证和幂等处理，不重定向 POST。
- 测试结果绑定完整配置 hash（含主备 revision/Prompt/Schema）；探针结果不能因修改草稿复用。同一配置重新测试可行，修改创建新 binding。启用重新检查禁用/撤销状态及能力测试结果。

### 7.3 迁移与回退步骤

1. 增量创建控制/引用/备用数据结构；根据现有 active 初始化 managed，没有纳管的用途显式初始化 legacy。发现矛盾状态或无法还原历史 revision 时报告并停止该用途迁移，不猜测历史密钥。
2. 回填任务引用及配置 revision；在回填至约束生效窗口内暂停新建绑定/清理和引用写入，或采用已验证双写方案，避免漏引用。保留原 dimension 和旧参数默认值；完成 Alembic metadata 检查后再启用新读取路径。
3. 环境 LLM 完整 `/chat/completions` URL 通过明确适配器拆解为 base/path；模板已有 `/v1` 不重复拼接 `/v1/models`。保留 OpenAI-compatible 与本地适配器差异，不宣称所有厂商路径统一。
4. 上线前分别在宿主 Python 和全容器模式执行出站预检；旧 HTTP/内网或非 443 地址不自动获得豁免，需部署目标登记或端点修正后才切流。此为有意安全收紧，不承诺未经预检的零中断。
5. 保留 feature flag 灰度新读取/UI；回退应用版本前核对其是否理解 managed/disabled 和撤销状态。旧版本不具备安全控制时禁止直接回退，使用已修补兼容版本；不执行破坏性降级迁移，不撤销审计或清理 tombstone。

---

## 8. 测试场景与质量门禁

### 8.1 自动化测试场景覆盖

| 测试维度 | 测试用例 | 验证目标 |
| :--- | :--- | :--- |
| **出站安全** | `test_gateway_blocks_private_ips` | 验证尝试连接 127.0.0.1、192.168.1.1、169.254.169.254 被拦截并抛出校验异常 |
| **出站安全** | `test_gateway_blocks_http_redirect` | 验证服务商返回 301/302 重定向时被网关主动阻断 |
| **一致性** | `test_atomic_switch_preserves_share_lock` | 验证全量重建切换时持共享表锁，校验题目哈希完全一致才提交 |
| **一致性** | `test_cleanup_blocks_in_flight_jobs` | queued/running/可重试 failed 与有效检索租约均阻止物理清理 |
| **沙盒契约** | `test_playground_threshold_mapping` | 验证 0.942 严格映射为 `similar_candidate`，0.985 映射为 `auto_duplicate` |
| **沙盒限流** | `test_playground_rate_limit_and_budget` | 验证单用户超频（>20次/分）或超大文本输入时返回 429 / 422 |
| **服务发现** | `test_model_discovery_fallback_on_error` | 验证上游 `/v1/models` 返回 404/500 时，平滑降级为预设列表并标识 fallback |
| **发布一致性** | `test_old_snapshot_publication_after_switch` | v1 导入在 v2 新题发布后恢复，必须在 v2 重新校验并写 v2 向量，不能漏判或只写 v1 |
| **发布竞争** | `test_concurrent_publication_and_generation_change` | 两个真实发布事务及切换并发，无混空间；内容/策略/题库版本变化使旧审核依据失效 |
| **清理竞态** | `test_cleanup_reference_race_and_late_write` | 清理与引用创建/失败恢复互斥，迟到 Celery 写回被执行 token 拒绝 |
| **清理恢复** | `test_cleaning_resume_and_snapshot_expired` | 分批删除崩溃可幂等恢复；cleaned 返回不可自动重试错误并保留 tombstone |
| **锁与死锁** | `test_switch_lock_lifetime_and_timeout` | 两个 PostgreSQL 连接验证写入阻塞/释放、统一锁序、锁超时回滚后旧版本继续生效 |
| **可靠投递** | `test_rebuild_outbox_redelivery_and_cancel` | 提交后进程崩溃仍可投递，重复执行/取消/旧任务切换不破坏单活 |
| **缓存传播** | `test_pubsub_loss_and_cache_expiry` | API/Worker 漏消息、断连、提交后未广播，过期均读主库；不可用时不放行 |
| **CAS** | `test_generation_aba_and_idempotency` | 启用→回滚→旧 CAS 被拒绝；幂等请求不二次递增 generation |
| **禁用与凭据** | `test_disabled_legacy_and_revision_revocation` | 无 active 不自动 env 回退，旧快照/备用不绕过撤销，旧 401 不污染新 revision |
| **出站绕过** | `test_target_id_and_path_escape` | 绕过 UI 任意 URL、authority/path 编码逃逸、代理变量不改变目标 |
| **DNS/容器** | `test_dns_rebinding_and_compose_recreate` | 混合公网私网答案、mapped IPv6、白名单越界被拒绝；容器换 IP 后在预算内恢复 |
| **预算并发** | `test_distributed_diagnostic_budget` | 多进程总并发不超 3，累计预留原子化、依赖恢复不重置预算、超时不退还未知消耗 |
| **故障优先级** | `test_failover_deadline_and_error_scope` | Retry-After/备用共用 3 次及 deadline；向量 401/TLS 不重试；模型 403 不阻断其他模型 |
| **沙盒纯度** | `test_playground_no_business_writes` | 高分/低分均不写题库/审核队列；非默认阈值及边界值映射正确，校准不默认继承 |
| **输出安全** | `test_final_dom_and_render_limits` | 最终 DOM 无脚本/危险链接/外链图片，公式正常显示，宏/节点超限退纯文本 |
| **隐私** | `test_error_and_telemetry_redaction` | 使用虚构秘密和正文 canary，校验错误/日志/APM/任务结果均不含 canary |
| **迁移兼容** | `test_migration_legacy_routes_and_references` | 存量参数/failed 引用回填正确，完整 URL 不重复拼接，旧路由权限和新 CAS 均验证 |
| **策略与授权** | `test_import_split_strategy_contract` | 默认/旧任务为 rule，llm 需管理员费用确认与 generation，重复上传不因策略变化重复调用 |
| **批次快照** | `test_llm_split_batch_snapshot` | 发现期间切模不改变新子任务快照，批次/子任务引用可正确释放或保留 |
| **来源校验** | `test_llm_split_source_coverage` | 未知 ID、遗漏、交叉、共享题干、分离答案、图片映射及未题号场景均有明确处理 |
| **长卷恢复** | `test_llm_split_windows_and_resume` | 边界有界重规划、最大窗口/题数、失败无部分候选、成功窗口复用、迟到写回拒绝 |
| **生产预算** | `test_llm_split_production_budget` | 独立 2 并发与任务/批次/用户/全局额度，重试不重置用量，未知请求不假称取消计费 |
| **正式闭环** | `test_llm_split_to_review_pipeline` | 合法结果进入现有向量与人工审核，LLM hard gate 不被相似度自动重复分支绕过；历史结果保留 |

### 8.2 质量门禁
- 最终门禁以 `.github/workflows/ci.yml` 为准：仓库预检、环境脚本契约、后端 lint/pytest、`alembic upgrade head` 与 `alembic check`、前端 lint/test/build、既有浏览器和隔离后端 E2E 均保持通过。
- 新增 Playground E2E 必须加入 CI 实际执行列表，不能只创建测试文件；使用受控上游模拟验证，不在 CI 调用计费服务。权限测试禁止借测试旁路跳过管理员校验。
- 锁、清理和发布竞争必须使用真实 PostgreSQL 多连接；跨进程限额使用真实 Redis，不以单进程 Mock 替代一致性验收。故障注入覆盖上述矩阵，记录 SLO、锁持有时间和预算结果。
- 联调按 `docs/guides/前后端联调测试指南.md` 执行；本规格修订只验证文档结构和契约自洽，不声称以上业务测试已经完成。

---

## 9. 实施阶段规划 (Refined Phasing Plan)

- **阶段一 (MVP - 服务商生态、安全出站网关与向量沙盒)**：
  - 交付严格出站安全网关（SSRF 防御、DNS 固定、白名单机制）。
  - 交付服务商连接管理（厂商预设、延迟探测、可用模型列表拉取与优雅降级）。
  - 交付 Playground 题目向量相似度比对沙盒（严格校验 `0.92` / `0.98` 阈值语义与限流）。
  - 交付基础调用指标与审计元数据记录。
  - 先交付用途控制/引用安全、发布跨版本复核与兼容迁移底座；这部分是向量切换/清理上线前置条件，不推迟到 LLM 阶段。MVP 范围因此增加，应按逻辑批次验证交付，不与 UI 一次性大提交。
- **阶段二 (全景用途矩阵 - 纳管切题与审核 LLM)**：
  - 将 `llm_analyzer` 与 `llm_auditor` 接入 `model_bindings` 体系，支持热切换与 CAS 并发保护。
  - 交付 Playground 大模型切题结构化测试（带 XSS 净化与 KaTeX 渲染）。
  - 在阶段一显式来源底座上接入 LLM legacy 适配、主备 revision 快照、有界缓存及准入撤销。
  - 接入正式导入的显式 rule/llm 策略、分窗来源校验、生产预算、检查点和人工审核保护；同步新建导入/重新切题 UI。沙盒与正式切题共用 Schema/来源校验，但预算与落盘边界独立。
  - 梳理 MinerU 运行态参数与只读观测面板。
- **阶段三 (可观测性与运维大盘)**：
  - 交付今日/近 7 天调用量、Token 统计大盘与实时调用流水表格。

## 10. 二轮评审闭环与交付边界

| Round 2 问题 | 本版规范位置 | 实施放行证据 |
| :--- | :--- | :--- |
| 旧快照过时/物理清理 | §3.1 发布步骤、引用与回收 | 跨切换发布、failed 恢复、清理竞态测试 |
| Pub/Sub 丢失/ABA | §3.1 LLM 热切换、§3.2 控制行 | 缓存失效故障注入、CAS 回滚竞争 |
| 禁用与 env 回退冲突 | §7.1、§7.3 | 显式来源及主库失败测试 |
| 备用配置漂移/熔断误伤 | §3.2、§4.3 | revision 隔离、总尝试预算测试 |
| 内网解析与 URL 逃逸 | §4.1 | 宿主/容器预检及绕过测试 |
| 沙盒副作用/累计预算 | §4.2、§4.4 | 零业务写入、分布式预算测试 |
| XSS/锁窗口/迁移残留 | §3.1、§5.2、§7.3、§8 | 最终 DOM、真实事务和 CI 迁移检查 |
| 正式 LLM 切题（用户确认新增） | §3.3、§4.2(4)、§8 | 规则默认不变、显式授权、来源/长卷/预算/恢复及人工审核闭环 |

本版完成的是设计契约修订，不替代代码审查、安全测试和上线批准。实现若不能满足以上约束，应缩减开放能力并明确标注，不以静默回退、关闭 TLS、跨模型复用向量或跳过测试维持表面可用。
