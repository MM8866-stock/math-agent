# 工程规范索引

本目录保存项目长期有效的工程约定，在需求设计、实施计划、编码和审查阶段读取。

- 文档规范：[`docs-guidelines.md`](docs-guidelines.md)：语言与基本形态、归档位置、命名、文档头部与状态、内容要求、引用与链接、索引维护、变更与归位、验证、临时产物。文档相关的规则以它为准，其他位置只引用不重复。
- 配置解耦规范：[`configuration-decoupling.md`](configuration-decoupling.md)：配置建模与变更保持单一职责，必要联动须经用户同意，生效范围和任务实际值明确可见；适用于设置界面、API、默认值和任务快照。
- 后端规范：[`backend/index.md`](backend/index.md)
- 前端规范：[`frontend/index.md`](frontend/index.md)

涉及认证、权限、文件上传、SQL 或敏感信息时，必须额外读取并执行 [`backend/security-guidelines.md`](backend/security-guidelines.md)；出站网络的信任边界见 [`../safe-http-convergence.md`](../safe-http-convergence.md)（`safe_http` 与模型服务配置两条路径策略不同，不得混用）。

各规范的逐文件清单在[后端规范索引](backend/index.md)与[前端规范索引](frontend/index.md)里；本文件只做顶层入口。

这些文件是项目的工程事实源，持续维护。
