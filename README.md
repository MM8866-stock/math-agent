# Math Agent 题库工作台

Math Agent 是面向数学资料的全栈题库工作台：支持导入 PDF 或提交组卷网批次，经异步解析、题目定位、主视觉识别与统一 AI 审核生成候选题，经人工核对入库后可进一步开展题目后台初加工、知识点/难度分析、条件式智能组卷与难度参考盲审。外部解析和模型结果可能有误，需要人工核对；不承诺适用于所有 PDF。

## 当前能力与入口

- **PDF 与组卷网异步导入**：支持本地 PDF 批量上传（`POST /api/v1/imports/file`）与组卷网两阶段串行逐题批次（`POST /api/v1/imports/zjw-batches`）；Celery 推进持久化阶段状态机，覆盖 MinerU 解析、题目定位、裁剪审核与故障恢复、主视觉识别、统一 AI 审核、向量化与查重分流。代码见[导入接口](backend/app/api/imports.py)、[阶段调度](backend/app/tasks/import_pipeline/dispatcher.py)和[导入中心](frontend/src/features/imports/ImportCenter.tsx)。
- **按卷/逐题审核与共享题库**：审核工作台支持来源材料对照、配图归属编辑、拒绝题按建议重生成、批准入库与重复题关联；正式题与试卷通过 `paper_questions` 组织，可检索、编辑和刷新向量。入口见[审核接口](backend/app/api/reviews.py)、[题目接口](backend/app/api/questions.py)和[试卷接口](backend/app/api/papers.py)。
- **AI 解答与独立分析**。重新生成的[解答](backend/app/services/question_processing/)先供预览，选择保存后才更新 AI 解答和检索索引。[生成难度与知识点](backend/app/api/question_metadata.py)同时分析课程范围、知识点、解题方法和三维难度。系统按知识广度、运算复杂度和数学思维难度[查表定级](backend/app/services/metadata/matrix.py)，分为简单、中等、较难、极难。历史试评文件仅供只读展示，新结果不得按历史格式生成或写入。
- **条件式智能组卷与难度校准**：支持按知识点、题型、学段、不限难度或估计难度生成预览卷并冻结不可变题目/配图快照，另提供独立难度参考批次与盲审标注入口。代码见[组卷接口](backend/app/api/paper_composer.py)、[难度校准接口](backend/app/api/difficulty_calibration.py)和[组卷界面](frontend/src/features/paper-composer/)。
- **模型服务中心与可观测性**：独立管理服务商连接、用途绑定、流程预算策略、Token 用量与费用统计；全链路透传 `X-Trace-ID` 并提供独立本机日志平台。见[模型服务中心使用手册](docs/guides/模型服务中心使用手册.md)与[本机日志平台使用指南](docs/guides/本机日志平台使用指南.md)。

前端为 Next.js / React / TypeScript，浏览器通过同源 `/api/v1` 访问 Python FastAPI；PostgreSQL（pgvector）、Redis 和 Celery 承担存储与异步调度。Python 是当前主后端，[Java 后端](backend-java/README.md)仍处于冻结的迁移隔离阶段，尚未正式切换。详细边界见[系统完整架构](docs/engineering/architecture/系统完整架构.md)。

## 身份认证与安全边界

- 已接入本机 CLI 账号管理（Argon2id）、服务端可撤销浏览器会话与浏览器族代次 CAS 校验；前端经 `/api/v1/auth/me` 恢复身份，不再由构建变量默认认定管理员；退出使用永久请求去重防止旧操作撤销新登录。源码见[认证接口](<backend/app/api/browser_auth.py>)、[会话事务](<backend/app/auth/store.py>)与[前端认证状态](<frontend/src/lib/auth/AuthProvider.tsx>)。
- 旧 Bearer／RPC 离线 JWT 保留兼容语义，不随浏览器退出、改密或禁用即时撤销。测试鉴权旁路（`AUTH_BYPASS_FOR_TEST`）仅用于非生产隔离测试，共享题库不是多租户隔离系统；首阶段浏览器认证仅支持本机 `127.0.0.1` 回环链。

## 当前验证与边界

- **隔离认证与导入恢复矩阵**：桌面认证与移动模拟（[§2.34](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#234-桌面认证与-pixel-7-模拟烟测2026-11-20>)）、会话自然过期与并发 `401`（[§2.39](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#239-真实-chromium-并发业务-401-与自然过期回归2026-11-20>)）、PDF 导入 `503` 重试恢复（[§2.44](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#244-当前提交的本机导入恢复轮2026-11-20>)）、Worker 租约接管（[§2.32](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#232-真实-worker-接管与正式题库验收2026-11-19>)）及空库/合成历史库迁移预演（[§2.46](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#246-主树整合候选的两次专用实库迁移预演2026-11-20>)）均已形成分层证据；同版四场景矩阵在本机与独立私有 GitHub Actions 上分别连续通过三批（零 Playwright 自动重试，见[§2.50](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#250-同版四场景本机矩阵三批全绿2026-11-22>)与[§2.63](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#263-同版本远端四场景连续三批通过2026-11-23>)）。上述轮次使用受控解析与模型替身，不代表真实模型识别质量。
- **条件式组卷与估计难度试点**：首批组卷/私有快照与严格估计难度小批试点见[首批验收](<docs/delivery/reports/2026-11-09-条件式智能组卷首批实施与验收记录.md>)与[试点报告](<docs/delivery/reports/2026-12-03-估计难度组卷实施与试点.md>)；个人标尺人工校准与真实许可样本质量评测仍未完成。演示口径与已知限制见[面试项目演示指南](<docs/guides/全栈面试项目演示指南.md>)。

## 快速启动

请按[macOS 部署指南](docs/guides/macOS部署指南.md)准备环境、重启四服务（api、worker、beat、web）及排障；应用服务只在主工作树部署，避免与开发工作树争用资源。其他运行方式见[指南索引](docs/guides/README.md)。

## 代码与文档

- [backend](backend/)：Python API、业务服务、数据模型、Celery 任务与 Alembic 迁移。
- [frontend](frontend/)：Next.js 页面、交互与同源 API 客户端。
- [backend-java](backend-java/)：Java 迁移工作（冻结隔离状态，非当前主后端）。
- [docs](docs/README.md)：指南、工程事实源及交付文档（自动校验命令：`python3 -S scripts/check_docs.py`）。
- [面试项目演示指南](docs/guides/全栈面试项目演示指南.md)：讲解提纲、技术故事和真实贡献填写位置。
