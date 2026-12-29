# Math Agent 项目协作说明

## Codex 子代理

代理分工、模型、推理强度、测试与验收统一遵循 `~/.codex/AGENTS.md` 及其引用的全局配置。项目与全局规则冲突时，以全局规则为准。

## 部署与重启服务（先看这里）

宿主六进程（api、worker、english-worker、beat、web、portal）由 `scripts/app-services.sh` 后台管理，`restart` 只重启应用进程、不跑数据库迁移。portal 是学生手机端，唯一允许经隧道对公网暴露的进程。

**所有修改完成后，交付前必须在主工作树执行 `./scripts/app-services.sh restart` 重启 api、worker、english-worker、beat、web、portal 六个服务，并用 `status`、后端健康接口和前端页面确认启动成功；不能以热更新、仅重启单个服务或静态检查通过代替，启动失败须排查修复后再交付。**

```bash
export PATH="$(brew --prefix node@24)/bin:$PATH"   # 前端 engines 与 doctor 的硬性下界是 Node 24
./scripts/dev-services.sh start                    # PostgreSQL/Redis，幂等
cd backend && .venv/bin/python -m alembic upgrade head && cd ..   # 有新迁移时必须
./scripts/app-services.sh restart                  # 应用六进程
./scripts/app-services.sh status                   # 部署后确认
```

- 验证：`curl --fail http://127.0.0.1:8000/api/v1/health` 返回 `{"status":"ok"}`，`curl --fail -o /dev/null -w '%{http_code}\n' http://127.0.0.1:3000/imports` 返回 200，`curl --fail http://127.0.0.1:8100/healthz` 返回 `{"status":"ok"}`。
- 日志在 `~/.local/state/mathagent-app/logs/<服务>.log`（可用 `./scripts/app-services.sh logs` 查看；因 macOS TCC 限制 launchd 直接打开 `~/Documents` 日志路径）；排查见 `docs/guides/macOS部署指南.md`。

## 开发方式

- 默认快速迭代：一次会话交付一个端到端可用的纵向切片，不拆碎子任务；需求不清先对齐边界再动手。
- **默认最小测试验证**：改动完成后默认只跑与本次改动直接相关的最小测试集 + 静态检查（后端如 `ruff` 与目标 `pytest` 文件/用例并优先加 `-x` 快速失败，前端如 `lint`、`typecheck` 与直接相关的单测文件）；除非用户明确要求全量回归，否则不擅自扩跑全量单元测试或重型历史数据库集成大套件。
- **后端三级分层回归**：统一入口 `./scripts/backend-tests.sh`（路由单一事实源 `backend/tests/tier_router.py`），支持 `l1`（改动关联/纯单测快检）、`l2`（核心 `unit+db` 门禁，按变更动态追加迁移/离线工装，命中公共底座自动升 `l3`）与 `l3`（全量四层 + `shard_plan --verify` 完整性核对）。
- **查询后端全量结果**时先运行 `./scripts/backend-tests.sh report` 刷新 `.runtime/reports/backend-tests/latest.md` 和 `latest.json`。按所问环境、实际结束时间查阅 `summary.md`、`summary.json` 及原始校验，核对测试提交、当前 HEAD 和未提交改动。若最近一次未完整执行，同时说明最近一次完整结果。引用时写明环境、提交、时间、计时范围和失败或跳过数量。历史记忆只用于定位，缺少实测时明确说明。
- 本地 L3 自动归档。Phoenix 分片结果同步到 `.runtime/reports/phoenix-backend-<提交>-<YYYYMMDD>[-<运行编号>]/` 后执行 `report`，保留每轮独立目录和 `wall-timing.txt`、`verify.json`。GitHub Actions 的 L3 摘要见对应运行的作业摘要与 `backend-l3-*` 产物。本地索引仅覆盖本机已有记录。
- 卡住时先定位根因再改，不做反复局部试错；跨会话大改动先写计划（文件、接口、验证命令、提交边界）。
- 用户明确要求特定流程或继续已有计划时，按其要求执行。

## 修复原则：全流程最优，上游优先

- **追到最早出错层**：沿输入、定位/识别、协议输出、持久化、规则组装、审核到界面定位根因，以端到端正确性与长期维护成本选方案，不用“改动最少”或“当前样本能过”代替根因修复。
- **语义交上游 LLM，确定性交下游程序**：字段含义、题干/选项/答案/解析归属与跨片段关系等依赖上下文或视觉理解的判断，通过完善上游提示词、输入与结构化输出显式声明；下游只做确定性结构/来源校验并忠实消费，不用坐标、邻接、阅读顺序或关键词启发式替代，也不静默掩盖上游缺失。
- **不按 PDF 样本堆规则**：新增规则前须能说明其跨排版成立的稳定不变量、边界与反例；需要持续为版式加分支时，应重审上游协议与流程。
- **不确定就显式保留不确定**：证据不足或上下游冲突时，优先让上游/LLM 补充确认，仍无法确定的交人工，不得默认归类冒充已确认；临时兜底须范围明确、可观察、可退出。
- **全链路验证并清理旧补丁**：除问题样本外，覆盖不同版式、跨页/跨栏与歧义反例，如实说明覆盖范围；上游根因修复后，删除或限缩被替代的下游推断，历史兼容与新主流程分开处理。

## 代码设计原则

- 遵循 KISS、YAGNI 和 DRY 原则，以当前明确的业务需求为依据，优先采用直接、清晰、低复杂度的实现。
- 不为假设性的未来需求增加抽象层、扩展点或配置项，不引入无实际收益的设计模式、中间层、工具类和包装函数。
- 业务规则、状态定义与配置默认值保持单一事实源（SSOT），避免在上下游或前后端多处重复推导与维护。
- 在系统边界（外部输入、弱类型字典、反序列化数据、LLM 或外部服务输出等）校验不可信输入；内部逻辑信任已通过边界校验或强类型契约保证的数据，不重复校验。
- 禁止使用无业务依据的默认值、静默异常捕获和多层兜底；仅在可恢复或需转换异常语义时捕获异常，无法恢复时快速失败（Fail Fast）并保留定位上下文；确有业务依据的降级必须显式且可观察。
- 修改功能时，优先替换、合并或删除已失效的逻辑，避免不断增加判断分支，不通过特殊分支掩盖根本设计问题。
- 除非存在明确兼容需求，否则不保留废弃实现；删改业务逻辑时同步更新或删除对应的过时测试，不为旧测试保留废弃分支。
- 保留必要的安全校验、权限验证、事务一致性及资源释放机制。
- 控制修改范围，不进行与当前任务无关的重构。
- 完成后检查新增复杂度是否必要，以及是否存在可以删除的冗余代码。

## 新业务约束判别标准

只给“出错后难察觉、不可逆、或会污染下游状态”的边界加硬约束；只读统计、纯展示拼装和可随时重跑的局部逻辑保持轻量，避免过度设计。

- **写代码前五问自检**（命中任意一条即加对应约束，全不命中则保持轻量）：
  1. **不可逆或有外部成本**：正式入库、切换发布指针、调用付费模型、外部通知。
  2. **并发、重试或重入**：Worker、Beat 对账、人工操作或重复提交可能同时命中同一记录。
  3. **跨阶段持久化**：写入 `JSONB` 且供下游阶段或历史重放读取。
  4. **不可信输入源**：LLM 输出 JSON、外部网页/PDF、前端表单参数。
  5. **多状态或边缘终态**：涉及 `skipped_duplicate`、`cancelled`、`superseded`、`stale`、`failed` 等 3 个以上状态流转。
- **按风险分层加约束**：
  - **数据库硬约束**（唯一索引 / `CHECK` / 显式状态列）：并发抢占、幂等去重、发布结果互斥。
  - **强类型 Schema**（Pydantic 契约 + 静态检查）：跨阶段 `JSONB` 结构、LLM 与外部接口入出参。
  - **状态机矩阵单测**：重试/取消/覆盖/人工接管交叉流转，须显式覆盖全部非活跃终态。
  - **踩坑固化**：每次实盘或测试暴露边界缺陷，修复时同步补齐最小回归测试或数据库约束。

## 文档工作流与归档

**改文档后提交前必须通过 `python3 -S scripts/check_docs.py`；新建设计/计划/报告/调研/ADR 必须用 `python3 -S scripts/new_doc.py <spec|plan|report|analysis|adr> <主题> --summary "一句话"` 生成；弃用或已替代的设计/计划用 `git mv` 迁入 `docs/delivery/archive/`；新克隆执行 `git config core.hooksPath .githooks`，不得用 `--no-verify` 绕过失败。**

- 选目录与文档细则见 [docs/README.md](docs/README.md) 与 [文档规范](docs/engineering/standards/docs-guidelines.md)（命名、链接、索引与路径存在性已由 `scripts/check_docs.py` 自动校验，此处不重复）。已有文档默认原位维护，搬迁须先确认。
- 文档技能（如 `brainstorming`、`writing-plans`）仅按需使用，不作开发前提；调用前确认当前会话实际提供该 skill，不可用时如实说明，不得静默替代或恢复已停用的 Trellis / Superpowers 旧约束（见 [ADR-0009](docs/engineering/decisions/0009-停用-trellis-与-superpowers-约束.md)）。
- 状态与验证结果如实记录，未运行的检查不得写成通过；临时脚本、备份和原始日志放会话 scratch，不写入 `docs/`。

## 仓库事实

- 默认使用简体中文进行代码审查、评审回复、提交信息、变更总结与 PR 说明；按逻辑批次提交，不提交未完成的中间态。
- **后端维护边界**：主后端为 Python（`backend/`），`backend-java/` 已停止演进并冻结为历史参考；后续功能开发、接口契约变更、缺陷修复与测试**不再新增或修改任何 Java 代码与 Java 测试，不修改 `backend-java/`，也无需运行 Java 构建或测试**，仅维护 `backend/` 与 `frontend/`。Python 侧对接 Java 网关的 gRPC 适配层、RPC 单测与字段同步守卫已归档至 Git 标签 `archive/python-rpc-v1` 并从主分支移除，日常开发无需维护 gRPC/proto 投影；如后续重启 Java+Python 混合模式，可从该标签恢复并重新适配。
- 工程规范入口：[工程规范索引](docs/engineering/standards/README.md)；静态门禁见 `backend/ruff.toml`、`frontend/eslint.config.mjs`、`.github/workflows/ci.yml`。
- **必读触发条件**：涉及认证、权限、文件上传、SQL 或敏感信息时，先读 [安全规范](docs/engineering/standards/backend/security-guidelines.md) 与 [出站网络边界](docs/engineering/safe-http-convergence.md)；涉及配置建模、编辑/切换、默认值、任务快照或生效路径时，先读 [配置解耦规范](docs/engineering/standards/configuration-decoupling.md)；联调或导入实测遵循 [前后端联调测试指南](docs/guides/前后端联调测试指南.md)。
- **工作树隔离**：开发工作树默认只写代码并跑 lint/类型/单测，不起服务；确需手工试用时，先在主工作树 `./scripts/app-services.sh stop`，用完回主工作树重部署，避免共用同一套 PostgreSQL / Redis。全应用容器入口为 `scripts/integration-services.sh`（见 `docs/guides/Mac-Docker-Compose运行指南.md`）。应用六进程通过用户级 LaunchAgent（`com.local.mathagent-app.*`，`KeepAlive`）托管，脱离 AI 代理会话清理并在单服务异常退出时自动拉起；`stop` 会卸载并移除对应 plist。仓库不管理 Homebrew、Docker Desktop 许可或 macOS 系统权限。

## 前端开发补充约定

- Next.js 的 API、约定和目录结构会随版本变化。编写前端代码前，先阅读 `frontend/node_modules/next/dist/docs/` 中与改动相关的指南，并遵循其中的弃用提示。
- 在 frontend 目录及其子目录工作时，每完成一个可独立验收的小任务，必须立即提交一次本地 `git commit`，再继续下一个小任务；除非用户明确豁免，否则遵循本文件的其他协作和提交约定。
