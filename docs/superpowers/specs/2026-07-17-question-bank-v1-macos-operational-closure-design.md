# 共享题库 V1 Mac 本机运行闭环设计

> **状态：已批准（2026-07-17）。**
> **替代：** `2026-07-14-question-bank-v1-operational-closure-design.md` 中所有 WSL、systemd 和 Windows GitHub CLI 运行假设。
> **环境修订：**
> [`2026-07-18-question-bank-native-macos-development-design.md`](2026-07-18-question-bank-native-macos-development-design.md)
> 替代本文件第 2、3、4.1 节及第 8 节中的全应用 Compose、LaunchAgent 和环境验收
> 假设；同源 API、模型、受限导入、GitHub 同步及其授权边界继续有效。

## 1. 目标与交付成熟度

本设计将共享题库 V1 的运行目标从 `meng-wsl` 改为当前 Apple Silicon Mac。交付成熟度仍为 **V1 可用**：优先让本机能够稳定启动、完成一次受限真实导入并留下可复核证据；不把高可用、跨机器部署、长期监控或大规模容量治理重新提升为当前阻塞项。

本期必须完成：

1. 先完成独立的 Mac 原生环境基线，使 Docker Desktop 中的 PostgreSQL/Redis 与宿主应用进程健康启动和恢复。
2. 在环境基线上继续使用非生产固定管理员身份、数据库优先的临时硅基流动 Embedding 配置和同源前端接入。
3. 从真实组卷网列表页完成一次两页、最多三张新试卷的低频受限导入验收。
4. 使用 Mac 本机 GitHub HTTPS 凭据链完成普通 Git 同步，不依赖 WSL、`gh.exe` 或 Windows Keyring。

答案解析生成、难度评估、知识点补全、RAG、其他来源适配、旧环境数据迁移、跨机器部署、生产监控和长期密钥轮换仍不属于本期范围。

## 2. 环境抽离边界

以下内容由独立的 Mac 环境设计和后续环境实施计划负责：Docker Desktop 就绪检查、Dockerfile、Compose 服务与卷、`.env.runtime`、Docker 忽略规则、开发覆盖、`dev-services.sh`、LaunchAgent、端口绑定、局域网显式开启、运行日志和环境指南。

环境基线完成前不得修改以下应用范围：`backend/app/**`、`frontend/src/**`、Pydantic 请求模型、数据库迁移、Embedding 服务逻辑、组卷网发现 worker 与标准 PDF 阶段。它的验收只证明当前应用可以在 Mac 中健康启动、停止和恢复，不证明模型或真实导入已完成。

本设计随后只负责需要应用行为变化的四项工作：同源 API、运行时模型 bootstrap、受限组卷网策略和真实导入/发布验收。环境交付与应用交付各自独立提交、独立回滚。

## 3. 已核对的 Mac 环境

- 系统为 macOS 26.5.2，架构为 `arm64`。
- Docker Desktop 4.82.0 已安装并启动；Docker Client/Server 为 29.6.1，Compose 为 v5.3.0，已成功运行 ARM64 `hello-world` 容器。
- Docker Engine 可用 10 CPU 和约 7.75 GiB 内存，使用 `aarch64` Linux VM。
- `launchctl` 可用；本机没有 `systemd`、`loginctl`、`hostname -I` 或 WSL 用户服务。
- Mac 当前没有 `gh`，Git `origin` 保持 HTTPS；macOS Keychain 或显式 GitHub CLI 登录是后续普通 push 的前提。
- 当前仓库尚无 Compose 文件、Dockerfile、`.env.runtime`、运行服务脚本或 Mac LaunchAgent 安装器。

Docker Desktop 的首次安装、许可接受和特权组件授权已由本机 GUI 完成；后续实现只检查 `docker version` 与 `docker compose version`，不在项目脚本中重新安装 Docker Desktop。

## 4. Mac 应用接入架构

本节描述应用接入依赖的环境契约；运行拓扑以 2026-07-18 Mac 原生环境设计为唯一事实源，本设计不再重复定义 LaunchAgent 或全应用 Compose。

### 4.1 环境前置契约

环境基线完成后，默认 Compose 只提供 `db` 与 `redis`；Alembic、FastAPI、Celery、Next.js 和 Playwright 在 Mac 原生运行。应用接入不重新定义 Dockerfile、Compose 依赖、端口、卷、`backend/.env` 或可选集成栈；这些内容以 2026-07-18 环境设计为唯一事实源。

### 4.2 应用接入边界

本设计后续允许的应用变更仅为：将浏览器 API 切换为同源 `/api/v1`、接入数据库优先的临时 Embedding bootstrap、冻结组卷网批次策略并执行真实验收。Mac 原生 Next.js 同源代理的内部目标为 `127.0.0.1:8000`；后端端口不作为浏览器正常入口。

## 5. 应用身份与模型

个人开发环境继续使用现有 `AUTH_BYPASS_FOR_TEST=1` 旁路，且只在 `ENV != production` 时生效。`backend/tests/test_api_auth.py` 继续证明 production 环境无法启用旁路。

环境基线提供权限受限且不泄露内容的 `backend/.env`。本设计只消费其中的 `SILICONFLOW_API_KEY` 与模型主密钥，不改变其初始化、权限、忽略规则或原生 Settings 读取方式。

模型初始化继续复用现有 provider、revision、binding、连接测试和审计服务：已有 active `question_embedding` binding 时保持不变；空库且非生产环境时才创建 `Qwen/Qwen3-Embedding-8B` 的 1024 维临时 binding。密钥替换必须是显式 CLI 操作，且只作用于命名临时服务商。

## 6. 受限真实组卷网导入

真实验收来源、业务限额和暂停规则保持不变：

- 从 `https://zujuan.xkw.com/gzsx/shijuan/jdcs/a310000y2026` 开始；
- 每个验收 batch 最多扫描 2 页、最多接收 3 张新试卷；
- 列表与详情请求在 10--20 秒之间随机等待；
- 403、429、登录/验证码限制页、超时、重复页面或下一页循环立即暂停 batch，不进行自动重试。

页数、新试卷预算和访问间隔必须写入 `ImportBatch.input_payload` 与审计证据。worker 只在数据库提交后派发新导入 job，并把不可变来源访问策略写入每个 job。标准 PDF 阶段只有首次抓取来源 HTML 时等待；复用已保存 HTML 不等待、不访问外站。错误、审计和验收报告不得保存 Cookie、Authorization、敏感 URL 查询或原始响应正文。

## 7. Mac GitHub 同步

项目 `origin` 继续使用 HTTPS。普通 `fetch` 或 `push` 前，操作人员必须在 Mac 终端完成以下任一受支持认证路径：

1. 安装 GitHub CLI 并执行交互式 `gh auth login --git-protocol https`，让 Git 使用 macOS Keychain；或
2. 在 Keychain 中已有可用的 HTTPS Git 凭据时直接验证 `git ls-remote origin refs/heads/main`。

项目脚本不保存 token、不调用 WSL 的 `gh.exe`，也不把凭据写入 `backend/.env` 或 `.env.runtime`。发布前必须 fetch、确认 `origin/main` 是本地 `main` 的祖先、检查敏感文件和质量门禁，再普通 push；分叉、认证失败或扫描失败时停止，禁止 force push。

## 8. 测试、验收与完成定义

应用自动化验证包含：

- 非生产管理员旁路、生产拒绝旁路、运行密钥权限和无秘密输出；
- 临时 Embedding 的数据库优先、1024 维验证和显式密钥替换；
- 组卷网批次限制、等待注入、两页/三张停止、限流暂停与安全错误映射；
- 后端 Ruff/pytest/Alembic、前端 lint/Vitest/build/共享题库 Playwright E2E。

手工验收包含：

1. 环境基线已验证 Python 3.14、Node 24、Docker/Compose、默认 db/redis、原生应用进程、数据保持与可选集成栈回退。
2. Mac 本机前端、同源 API 和应用级安全边界正常；显式局域网绑定仅在需要时测试。
3. 真实硅基流动返回 1024 维向量；受限组卷网 batch 成功形成至少一张正式题，或以真实外部限制安全暂停。
4. `docs/reports/集成测试记录.md` 记录脱敏证据、未覆盖项和外部失败事实。
5. Mac GitHub 认证、全量质量门禁和普通 push 均有最新成功证据。

本设计完成后，旧 WSL 实施计划不再作为执行入口；须基于本设计重新生成 macOS 的逻辑批次实施计划。生产登录、公开网络暴露、跨机器部署、长期监控和高级密钥轮换继续记入后续加固，不阻塞 V1 本机闭环。
