# Math Agent 项目协作说明

## 部署与重启服务（先看这里）

宿主四进程（api、worker、beat、web）由 `scripts/app-services.sh` 后台管理，`restart` 只重启应用进程、不跑数据库迁移。

**所有修改完成后，交付前必须在主工作树执行 `./scripts/app-services.sh restart` 重启 api、worker、beat、web 四个服务，并用 `status`、后端健康接口和前端页面确认启动成功；不能以热更新、仅重启单个服务或静态检查通过代替，启动失败须排查修复后再交付。**

想要部署服务，推荐以下命令：

```bash
export PATH="$(brew --prefix node@24)/bin:$PATH"   # 前端 engines 与 doctor 的硬性下界是 Node 24
./scripts/dev-services.sh start                    # PostgreSQL/Redis，幂等
cd backend && .venv/bin/python -m alembic upgrade head && cd ..   # 有新迁移时必须
./scripts/app-services.sh restart                  # 应用四进程
./scripts/app-services.sh status                   # 部署后确认
```

- 验证：`curl --fail http://127.0.0.1:8000/api/v1/health` 返回 `{"status":"ok"}`，`curl --fail -o /dev/null -w '%{http_code}\n' http://127.0.0.1:3000/imports` 返回 200。
- 日志在 `.runtime/logs/<服务>.log`；单服务重启与常见失败排查见 `docs/guides/macOS部署指南.md` 的「部署与重启服务」。


## 开发方式

- 默认快速迭代：一次会话交付一个能实际点开使用的纵向切片，从界面直通数据库，不拆子任务。
- 开工前先对齐范围：需求不清时先问清目标与边界，不靠猜测直接动手。
- 确实卡住时用系统化排查：先定位根因再改，不做反复的局部试错。
- 跨会话的大改动先写下计划（文件、接口、验证命令、提交边界），便于中断后恢复。
- 用户明确要求某种流程或要求继续已有计划时，按其要求执行。

## 修复原则：全流程最优，上游优先

- **先看全流程，再选修复点**：沿输入、定位/识别、协议输出、持久化、规则组装、审核到界面追踪根因，明确错误最早在哪一层产生。以端到端正确性、职责清晰和长期维护成本选择方案，不以“改动最少”“当前样本能过”代替最优修复。
- **上游能表达和约束的，不交给下游猜**：字段含义、内容归属、关联关系等应在信息最充分的上游明确，通过提示词、输出协议和必要校验落实。下游忠实消费明确结果，不重复推断，不用补丁规则掩盖上游缺失或错误；校验发现缺失应回到责任环节纠正，而不是静默补成确定结论。
- **适合 LLM 的语义判断，优先交给 LLM**：题干/选项/答案/解析归属、跨片段关系等依赖上下文或视觉理解的问题，优先完善 LLM 的输入、职责、提示词和结构化输出，不强行用坐标、邻接、阅读顺序或关键词规则替代。程序规则负责确定性的结构校验、身份/来源一致性、安全边界和执行控制，不能将语义启发式包装成硬约束。
- **不按 PDF 样本堆适配规则**：新增规则前必须说明它依赖的稳定不变量、适用边界、反例和后续维护成本。无法证明跨排版成立的经验，不得写成通用规则；不能因一份 PDF 或一道题通过，就承诺适用于所有解析文档。若方案需要不断为版式加分支，应重新审视上游协议与流程，而不是继续堆补丁。
- **不确定就显式保留不确定**：证据不足或上下游冲突时，优先让上游/LLM 补充确认，仍无法确定的交人工；不得默认归类后冒充已确认。必要兜底必须范围明确、可观察、可退出，不能成为绕开根因修复的长期主流程。
- **按全链路验证，并处理旧补丁**：除实际问题样本外，验证不同版式、跨页/跨栏、缺失与歧义反例以及既有正确流程；如实说明验证覆盖，不宣称有限测试证明所有 PDF 都适用。上游根因修复后，应检查并删除或限缩被替代的下游推断，避免两套逻辑互相覆盖；历史兼容需求与新任务主流程分开处理。

## 文档工作流与归档

**新增或修改文档后，提交前必须运行 `python3 -S scripts/check_docs.py` 且结果为 PASS；新建设计、计划、报告、调研或 ADR 必须用 `python3 -S scripts/new_doc.py <spec|plan|report|analysis|adr> <主题> --summary "一句话"` 生成，不手写文件名和索引条目。已弃用或已替代的设计/计划用 `git mv` 迁入 `docs/delivery/archive/`；索引条目只写一句范围、终态与边界；链接 Markdown 文档用章节锚点，不用 `.md#L行号`。新克隆先执行一次 `git config core.hooksPath .githooks` 启用提交前检查，不得用 `--no-verify` 绕过失败。**

- 仅按需使用文档工作流：用户点名，或中大型新功能需要需求澄清、方案比较时，可使用 `brainstorming`；设计已确认且需要实施计划时，可使用 `writing-plans`。不把插件作为项目运行或所有开发任务的前提。
- 小范围修复、给已有方案补图/改条款、更新测试记录时，直接修改对应文档，不强制重新讨论、生成计划或启动完整工作流。
- 使用前确认当前会话实际提供对应 skill，并读取已加载版本的真实说明；目录或历史缓存存在不代表技能可用。技能不可用时如实说明，可按普通流程完成同类文档；用户明确要求必须调用插件时，不得静默替代或声称已调用。
- 不因恢复文档技能而恢复 Trellis、固定子代理/模型、额外评审轮次或自动执行代码的旧约束。子代理与模型遵循运行时及用户配置；技能要求与当前约束冲突时先说明，不擅自扩大流程或伪称完整执行。
- 新建独立功能设计统一放 `docs/delivery/specs/`，对应实施计划放 `docs/delivery/plans/`，实际实施/测试/分析报告放 `docs/delivery/reports/`；长期规范与架构事实源在 `docs/engineering/`，文档目录是两级结构（`guides/`、`engineering/`、`delivery/`）。目录名不代表必须使用插件，普通流程产出的同类文档也放这里。
- 已有文档默认原位维护，不自动搬迁，也不在多个目录复制同一份可编辑事实源。模块参考与设计评审素材在 `docs/engineering/architecture/`，项目级路线图与运行账本在 `docs/delivery/plans/`；2026-09-28 经确认的目录整理见[归位记录](docs/delivery/archive/reports/2026-09-28-文档目录归位与命名统一.md)与[两级化记录](docs/delivery/archive/reports/2026-09-28-文档结构两级化与日期前置命名.md)，后续搬迁同样先确认再更新引用。
- 选目录先看 [docs/README.md](docs/README.md) 的「怎么用」，不在本文件重复。文档默认简体中文 Markdown，命名、归档、状态与验证规则以[文档规范](docs/engineering/standards/docs-guidelines.md)为准：归档型用 `YYYY-MM-DD-主题.md`（日期在前，便于排序），参考型不带日期，ADR 文件名 `编号-标题.md`。状态与验证结果如实记录，未运行的检查不得写成通过。临时脚本、备份和原始检查日志放会话 scratch，不写入正式文档目录。
- 决策依据：[ADR-0009（2026-09-25 修订）](docs/engineering/decisions/0009-停用-trellis-与-superpowers-约束.md)。本约定不自动安装、启用或卸载任何宿主插件。

## 仓库事实

- 默认使用简体中文进行代码审查、评审回复、提交信息、变更总结和 Pull Request 说明。
- 按逻辑批次提交，不提交未完成的中间态。
- 工程规范入口为 `docs/engineering/standards/README.md`；涉及认证、权限、文件上传、SQL 或敏感信息时额外读取 `docs/engineering/standards/backend/security-guidelines.md`。
- 设计或修改配置的建模、创建/编辑/切换、默认值、任务快照及生效路径前，必须读取并遵循[配置解耦与显式变更规范](docs/engineering/standards/configuration-decoupling.md)。
- CI 门禁见 `.github/workflows/ci.yml`；
  联调或导入实测遵循 `docs/guides/前后端联调测试指南.md`。

- 开发工作树默认只写代码并做类型检查与 lint，不起服务。确实需要在开发工作树手工试用时，先在主
  工作树 `./scripts/app-services.sh stop`，用完再回主工作树重新部署，避免两套服务共用同一套
  PostgreSQL / Redis。
  可选全应用容器入口为 `scripts/integration-services.sh`，细节见
  `docs/guides/Mac-Docker-Compose运行指南.md`。仓库不安装 LaunchAgent，也不负责
  Homebrew、Docker Desktop 许可或 macOS 系统权限。

## 前端开发补充约定

- Next.js 的 API、约定和目录结构会随版本变化。编写前端代码前，先阅读 `frontend/node_modules/next/dist/docs/` 中与改动相关的指南，并遵循其中的弃用提示。
- 在 frontend 目录及其子目录工作时，每完成一个可独立验收的小任务，必须立即提交一次本地 `git commit`，再继续下一个小任务；除非用户明确豁免，否则遵循本文件的其他协作和提交约定。
