# 仓库协作语言规范

- 默认使用简体中文进行代码审查、评审回复、变更总结和交付说明。
- 创建或更新 Pull Request 时，标题和正文必须使用简体中文。
- 如需引用英文技术名词、接口名、文件名、命令或错误信息，可以保留原文，但解释应使用简体中文。
- 若外部平台或工具自动生成英文内容，提交前应改写为简体中文。

## Git 提交节奏规范

- 默认要求：每完成一个可独立验收的小任务，必须立即提交一次本地 `git commit`，再继续下一个小任务。
- 小任务包括但不限于：单个 bug 修复、一次局部重构、一组配套测试补齐、一次文档或配置更新。
- 除非用户明确要求暂不提交、合并多个小任务后再提交，或当前工作仍处于不可验证的中间态，否则不要把多个小任务累计到一次提交中。
- 提交信息应清晰说明本次小任务的变更目的；如无其他要求，默认使用简体中文。
- 本规范对在本仓库中工作的所有 agent、子 agent 和并行 agent 均生效。

## 开发服务启动约定

- 需要启动本仓库本地开发服务时，默认优先使用项目根目录脚本：`.\scripts\start-dev-services.ps1`
- 该脚本会检查 PostgreSQL (`5432`) 和 Redis (`6379`) 是否已就绪，执行 `alembic upgrade head`，并按需启动或复用：
  - FastAPI 后端：`http://127.0.0.1:8000/api/v1/health`
  - Celery worker
  - Next.js 前端：`http://127.0.0.1:3000`
- 除非用户明确要求手动分步启动或需要特殊启动参数，否则 agent 不应再分别手工启动后端、worker、前端。
- 运行摘要默认写入：`C:\WINDOWS\TEMP\math-agent-dev-services\service-summary.json`
- 做前后端联调、导入三阶段实测、上传控件或任务状态排查时，必须参考：`docs/guides/前后端联调测试指南.md`

## 开发协作规范

开发主线是 **Superpowers**。需求讨论、设计确认、实施计划、测试驱动开发、代码审查和分支收尾，默认使用 Superpowers 对应 skill。

> 历史说明：项目曾使用 Trellis 管理任务和工程规范。2026-07-11 起改用 Superpowers，原因和迁移边界见 `docs/decisions/0007-迁移到-superpowers-开发主线.md`。`.trellis/` 仅保留为历史档案，不再作为活动任务、规范或流程事实源。

### Superpowers 开发流程

- 任何新增功能、行为变化或前端页面设计，在写代码前必须先使用 `brainstorming` 完成需求澄清、方案比较和设计确认。
- 用户确认设计后，将设计保存到 `docs/superpowers/specs/YYYY-MM-DD-<topic>-design.md` 并提交。
- 实施前使用 `writing-plans` 生成 `docs/superpowers/plans/YYYY-MM-DD-<topic>.md`，明确文件、接口、测试步骤和提交边界。
- 实现阶段优先使用 `subagent-driven-development`；紧耦合任务可使用 `executing-plans` 在当前会话执行。
- 功能、bug 修复和行为变化默认执行 `test-driven-development`；原型、生成代码和配置变更若需例外，必须先得到用户同意。
- 宣布完成前必须执行 `verification-before-completion`；提交或合并前执行代码审查和 `finishing-a-development-branch`。

### 前端原型与交互设计

涉及前端页面、组件或用户操作流程时，设计文档不能只有文字需求，必须包含：

- 页面入口、用户目标和完整操作路径。
- 页面线框图、可视化原型或明确的布局结构；适合视觉表达时优先使用 brainstorming 的 Visual Companion。
- 控件清单及按钮、输入框、选择器、弹窗的点击或变更事件。
- 默认、加载、空数据、禁用、成功、失败和权限不足状态。
- 二次确认、错误提示、成功反馈和关键界面文案。
- 前端状态与后端 API、请求参数、返回结果之间的映射。
- 可执行的单元测试、组件测试或 E2E 验收场景。

设计未覆盖上述交互契约时，不进入实施计划阶段。

### 安全审查

改动命中认证、权限、文件上传、SQL 或敏感信息时，设计、实施和审查阶段必须额外对照 `docs/engineering/standards/backend/security-guidelines.md` 逐项核对，并把相关测试和风险写入设计及实施计划。

### 质量门禁（最终一致性靠工程事实）

门禁命令与 `.github/workflows/ci.yml` 保持一致，避免两套标准：

- 改 `backend/`：`ruff check app/` → `python -m pytest tests/`
- 改模型 / 迁移：额外 `alembic upgrade head`
- 改 `frontend/`：`npm run lint` → `npm test`（vitest run）→ `npm run build`
- 联调 / 导入实测：按 `docs/guides/前后端联调测试指南.md`，并遵守教训账本 L-0001（验交付内容而非管道流动）

### 防重复与幂等

- 同一 `task_key`（如 `implement:fix-xxx:<commit>`、`review:current-diff:<commit>`）视为同一任务，不重复派发。
- 有副作用的操作（建 PR、发通知、部署、写库、插 middleware/配置）先 check-before-write，避免重复创建。

## 工具无关 Multi-agent 协作规范

本节是 Codex、Claude Code、Cursor 和后续工具共同遵守的最高事实源。Superpowers 继续负责 brainstorming、writing-plans、TDD、验证和分支收尾；Multi-agent 只负责执行已批准计划，不建立第二套需求或业务任务状态机。

### Project Goal 与 Supervisor

- Project Goal 的事实源是 `docs/superpowers/runs/<goal>.md` 与 Git，不是任何工具的原生任务状态。
- 一个 Goal 同一时刻只能有一个活动 Supervisor；Supervisor 可以来自任意支持工具。
- Supervisor 是唯一调度者和完成裁决者。子 Agent 只返回提交、测试、探索或 Review 证据。
- 新 Goal 先以 `unclaimed` 状态提交账本；首个 Supervisor 创建首次领取提交后才能派发 Agent 或修改业务代码，不要求不存在的释放提交。
- 跨工具交接必须按 `docs/engineering/agent-management/README.md` 执行释放提交和领取提交；异常接管必须记录原因并创建接管提交。

### 角色与容量

- 四种角色类别为 `backend_implementer`、`frontend_implementer`、`repo_explorer`、`milestone_reviewer`。
- 日常使用一至两个子 Agent，最多三个活跃子 Agent，Supervisor 不计入该上限；嵌套深度为一层，子 Agent 不再派生 Agent。
- Agent 按 Goal 复用，不按 Task 创建 fresh Agent；同角色第二实例只用于真正独立且隔离的任务。
- 子 Agent 是加速器而非前置依赖；创建、恢复或通信失败时 Supervisor 立即接管，不因工具故障把 Goal 标记为阻塞。

### 写入、审查与测试

- 共享工作区默认单写者；只有独立 worktree、互不重叠的文件所有权和稳定契约同时满足时才允许并行写入。
- 普通搜索、单文件修改、文档和配置由 Supervisor 直接完成。
- 每个里程碑至多一次综合 Review；修复交回原实现上下文，之后只复核原问题。
- 小任务只跑定向测试，逻辑批次跑模块检查，最终交付才运行完整质量门禁。
- 同一 `task_key` 不重复派发；派发前先查 Goal 账本，有副作用的操作继续执行 check-before-write。

### V1 阻塞标准

只有以下问题阻塞当前实现或审查通过：

- 主流程无法运行或结果明显错误；
- 与已批准设计、数据契约、API 契约或权限规则直接冲突；
- 数据丢失、不可恢复覆盖、确定性脏数据或错误关联；
- 可直接利用的权限绕过、密钥泄露、SQL 注入、SSRF 或任意文件访问；
- 支持环境无法启动、升级或执行当前主链。

极端并发、未来规模、长期密钥退役、罕见外部异常、增强监控和运维便利性记录为后续加固，不阻塞 V1。Reviewer 只能依据本节要求当前修复。
