# 后端目录结构

> 本文记录 `backend/` 的顶层分层职责，不维护会随迭代漂移的子目录明细（具体模块列表直接以 `backend/app/` 源码为准）。PEP 8 命名由 `backend/ruff.toml` 检查，ORM 模型注册由 `backend/tests/test_engineering_contracts.py` 校验。

## 顶层分层职责

| 路径 | 职责边界 |
|---|---|
| `backend/app/api/` | FastAPI 路由、请求入参解析、身份与会话依赖注入、响应组织；不堆积多步骤业务编排或复杂 ORM 操作 |
| `backend/app/auth/` | 本机账号密码校验（Argon2id）、浏览器族代次与服务端会话事务存储；认证安全策略集中于此与鉴权依赖 |
| `backend/app/services/` | 按业务域组织的用例、状态流转与查询写入（如导入、题目、试卷、组卷、元数据、审核、设置、组卷网等） |
| `backend/app/models/` | SQLAlchemy ORM 表映射；新增模型文件须在 `backend/app/models/__init__.py` 登记 |
| `backend/app/schemas/` | Pydantic 请求/响应与字段校验结构；不把 ORM 模型直接暴露为 API 契约 |
| `backend/app/tasks/` | Celery 任务入口、队列派发与周期对账；复用 `app/services/`，不复制业务规则 |
| `backend/app/clients/`、`llm/`、`pipeline/`、`rpc/` | 外部服务客户端、大模型执行器、解析管线组件与面向 Java 的受控 gRPC 能力服务端 |
| `backend/app/data/` | 内置元数据目录与难度规则种子数据 |
| `backend/app/utils/` | 可跨业务域复用的基础能力（安全、Trace 日志、存储、错误码等）；含业务状态与事务语义的代码放 `app/services/` |
| `backend/alembic/versions/` | 有序数据库迁移脚本，不放进应用运行模块 |

## 组织原则

- 新增功能优先归入已有业务域；模块变大时按查询、编辑、发布、删除等稳定职责拆分并维护包导出。
- 文件名与目录名沿用英文技术/业务标识，不含空格。
