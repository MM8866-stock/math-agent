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

旧 Bearer／RPC 离线 JWT 保留原语义，不随浏览器退出、账号改密或禁用即时撤销。测试鉴权旁路不得作为正式登录方案；共享题库不是多租户隔离。

## P0 验收进展（2026-11-23）

| 已通过的独立验证 | 证据边界 |
| --- | --- |
| [桌面认证与移动模拟](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#L676-L680>) | 本机真实 Chromium 验证登录、角色权限和迟到登录响应；Pixel 7 模拟覆盖登录与导入对话框交互，不是移动真机或文件上传测试。 |
| [会话自然过期与并发 401](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#L708-L712>) | 真实服务判定会话过期；两个业务请求各收到 `401` 后只观察到一次安全登录导航。测试账号缩短会话期限，不修改生产策略。 |
| [PDF 导入与失败恢复](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#L754-L760>)、[worker 接管](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#L663-L668>) | 真实浏览器、生产构建及专用 PostgreSQL／Redis／Celery 验证 `503` 后同任务 UI 重试、审核入库与重放、重复上传，以及旧 worker 返回后不覆盖接管者结果。MinerU 和模型使用固定替身；不是识别质量或任务恰好执行一次的证明。 |
| [整合候选数据库迁移](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#L768-L777>) | 空库和含合成历史记录的专用库分别通过迁移预演；未迁移日常业务数据库。 |

**本机重复性已验证，P0 尚未整体验收。** [固定提交四场景矩阵](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#L803-L816>)在同一宿主用新资源连续通过三批，共 12 次运行、21 个 Chromium 测试执行，零 Playwright 自动重试。同一套四场景也已在独立私有验证仓库的 GitHub Actions 上[同版连续通过三批](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#L948>)（12 个作业，均为首次尝试）；与本机三批分开计数。远端失败按已确认的[固定字段诊断](<docs/delivery/reports/2026-11-07-浏览器认证专用数据库阶段验收.md#L963>)验收，不上传 trace、截图或应用日志附件。有许可样本的真实模型评测、主工作树整合部署及部署后的登录与业务烟测也未完成。演示口径和已知限制见[面试演示指南](<docs/guides/全栈面试项目演示指南.md>)。

## 快速启动

请按[macOS 部署指南](docs/guides/macOS部署指南.md)准备环境、启动及排障；应用服务只在主工作树部署，避免与开发工作树争用资源。其他运行方式见[指南索引](docs/guides/README.md)。

## 代码与文档

- [backend](backend/)：Python API、业务服务、数据模型、Celery 任务与迁移。
- [frontend](frontend/)：页面、交互与同源 API 客户端。
- [backend-java](backend-java/)：Java 迁移工作，不是当前主后端。
- [docs](docs/README.md)：指南、工程事实源及交付文档。
- [面试项目演示指南](docs/guides/全栈面试项目演示指南.md)：讲解提纲、技术故事和真实贡献填写位置。
