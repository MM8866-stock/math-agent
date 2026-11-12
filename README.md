# Math Agent 题库工作台

Math Agent 是面向数学资料的题库工作台：导入 PDF 或提交组卷网来源，异步处理试卷并生成候选题，经区域和内容审核后关联正式题库。解析和模型结果可能有误，需要人工核对；不承诺适用于所有 PDF。

## 当前能力与入口

- **PDF 导入与任务**：支持选择文件或目录批量提交 PDF，服务端逐文件接纳、按内容识别重复；导入列表展示阶段、进度和错误，并提供相应控制操作。上传入口是 `POST /api/v1/imports/file`，只接受 PDF。代码见[导入接口](backend/app/api/imports.py)、[文件校验](backend/app/services/imports/files.py)和[批量上传](frontend/src/features/imports/usePdfBatchUpload.ts)。
- **异步处理和区域审核**：Celery 推进持久化任务；MinerU 解析、题目区域定位、人工区域确认、内容提取与后续处理分别有状态。入口见[导入中心](frontend/src/features/imports/ImportCenter.tsx)、[阶段调度](backend/app/tasks/import_pipeline/dispatcher.py)和[区域审核](frontend/src/features/imports/crop-review/CropReviewJob.tsx)。
- **候选审核与共享题库**：审核人员可查看来源、编辑和处理候选题；正式题与试卷通过关联记录组织，可检索和查看。入口见[审核接口](backend/app/api/reviews.py)、[题目接口](backend/app/api/questions.py)和[试卷接口](backend/app/api/papers.py)。
- **组卷网与模型配置**：支持提交组卷网批次；模型服务中心管理用途绑定等设置。见[组卷网服务](backend/app/services/zjw/)和[模型服务中心使用手册](docs/guides/模型服务中心使用手册.md)。

前端为 Next.js / React / TypeScript，浏览器通过同源 `/api/v1` 访问 Python FastAPI；PostgreSQL、Redis 和 Celery 承担存储与异步调度。Python 是当前主后端，[Java 后端](backend-java/README.md)仍是迁移工作，尚未正式切换。组件、数据关系与外部模型边界见[系统完整架构](docs/engineering/architecture/系统完整架构.md)。

## 身份现状与限制

本分支已接入本机 CLI 账号管理、Argon2id 密码计算与服务端可撤销浏览器会话。浏览器通过真实 `/auth/me` 恢复身份，前端不再由构建变量默认认定管理员；Cookie、安装身份与浏览器族代次共同校验，退出使用永久请求去重防止旧操作撤销新登录。源码见[认证接口](<backend/app/api/browser_auth.py>)、[会话事务](<backend/app/auth/store.py>)与[前端认证状态](<frontend/src/lib/auth/AuthProvider.tsx>)。

真实专用数据库、完整迁移图与 ASGI／Redis 场景已分层验证；本机真实 Chromium 的登录退出、角色／浏览器隔离及迟到 Cookie 三场景已整组通过。专用 production 轮已通过真实 UI 上传、sourceReady 首次人工批准、两条正式题与试卷关联及第二次独立 GET；新轮进一步验证旧审核 version 409→fresh version 200 同 formal ID，以及同 PDF 第二次真实 UI 上传 200 duplicate=true、新 skipped job 且正式关联不增。外部解析／模型使用受控替身，合成两题 PDF 不是质量样本。**外部失败重试／worker 恢复与重复会话竞态、移动端、三个干净环境、真实端到端 CI、有许可质量评测与主工作树整合部署仍待验收**，不能据此声称整个 P0 或项目已经生产就绪。配置、历史数据归属及证据边界见[面试演示指南](<docs/guides/全栈面试项目演示指南.md>)和[阶段验收报告第 2.20 节](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md>)。旧 Bearer／RPC 离线 JWT 保留原语义，不随浏览器退出、账号改密或禁用即时撤销。测试鉴权旁路不得作为正式登录方案；共享题库不是多租户隔离。

## 快速启动

请按[macOS 部署指南](docs/guides/macOS部署指南.md)准备环境、启动及排障；应用服务只在主工作树部署，避免与开发工作树争用资源。其他运行方式见[指南索引](docs/guides/README.md)。

## 代码与文档

- [backend](backend/)：Python API、业务服务、数据模型、Celery 任务与迁移。
- [frontend](frontend/)：页面、交互与同源 API 客户端。
- [backend-java](backend-java/)：Java 迁移工作，不是当前主后端。
- [docs](docs/README.md)：指南、工程事实源及交付文档。
- [面试项目演示指南](docs/guides/全栈面试项目演示指南.md)：讲解提纲、技术故事和真实贡献填写位置。
