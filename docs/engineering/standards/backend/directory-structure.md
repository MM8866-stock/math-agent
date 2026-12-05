# 后端目录结构

> 本文记录后端代码的实际分层，以及新代码应放置的位置。

## 概览

后端入口是 FastAPI，后台任务由 Celery 执行。HTTP 路由、业务用例、数据库模型、接口数据结构和外部服务客户端分开放置；新增功能优先归入已有业务域，避免在路由或入口文件中堆积业务流程。

## 目录布局

~~~text
backend/
├── alembic/
│   ├── env.py
│   └── versions/
└── app/
    ├── api/             # FastAPI 路由与请求依赖
    ├── auth/            # 本机账号密码（Argon2id）与可撤销浏览器会话存储
    ├── clients/         # 外部模型与向量服务客户端
    ├── data/            # 内置元数据目录与难度规则种子数据
    ├── llm/             # 大模型配置、调用与结果类型
    ├── models/          # SQLAlchemy ORM 模型
    ├── pipeline/        # MinerU 等解析管线组件
    ├── rpc/             # 面向 Java 隔离迁移的受控 gRPC 能力服务端
    ├── schemas/         # Pydantic 请求/响应结构
    ├── services/
    │   ├── composer_snapshots/     # 组卷不可变快照与配图冻结
    │   ├── difficulty_calibration/ # 难度参考批次与盲审标注
    │   ├── imports/                # 导入、定位、裁剪恢复与统一 AI 审核（含 stages/）
    │   ├── metadata/               # 知识点/难度分析流水线与人工决策
    │   ├── paper_composer/         # 条件式智能组卷预览与成卷
    │   ├── papers/                 # 试卷业务
    │   ├── question_processing/    # 正式题后台初加工与特征卡
    │   ├── questions/              # 题目、审核、发布与向量业务
    │   ├── settings/               # 模型服务、流程策略与审核策略设置
    │   └── zjw/                    # 组卷网采集、渲染、解析
    ├── tasks/           # Celery 任务（TraceTask）及 import_pipeline/
    └── utils/           # 安全、Trace 日志、存储、错误码等通用工具
~~~

## 模块职责

- `app/api`：解析 HTTP 输入、注入身份与数据库会话、调用服务并组织响应。不要在路由中编写多步骤业务规则或直接执行复杂 ORM 操作。
- `app/auth`：承载本机账号密码校验、浏览器族代次与服务端会话事务存储；认证安全策略集中在认证域与鉴权依赖，不散落到业务路由。
- `app/services`：承载业务用例、状态转换和查询写入逻辑。按业务域拆分；导入子阶段放在 `services/imports/stages`。
- `app/models`：定义 SQLAlchemy 表映射。新增模型后同步登记到 `app/models/__init__.py`，保证 Alembic 元数据发现完整。
- `app/schemas`：定义 Pydantic 请求、响应和字段校验结构；不要把 ORM 模型直接当作 API 契约。
- `app/tasks`：承载 Celery 任务入口、队列派发与周期对账；可复用业务服务，不复制一套业务规则。
- `app/clients`、`app/llm`、`app/pipeline`、`app/rpc`：分别放服务客户端、大模型执行器、解析管线组件及受控 gRPC 能力服务端。
- `app/utils`：只放可跨业务域复用的基础能力；具有明确业务状态和事务语义的代码应留在对应服务域。
- `backend/alembic/versions`：保存有序数据库迁移；迁移文件不放进应用运行模块。

## 模块组织与命名

- Python 包、模块、函数和变量使用 `snake_case`；类使用 `PascalCase`；常量使用 `UPPER_SNAKE_CASE`。
- 一个模块围绕单一业务职责组织。模块变大时按查询、编辑、发布、删除等稳定职责拆分，并同步调整包的导出。
- 新增 API 时在对应业务路由文件中定义，并将业务规则委托给对应 service；新增持久化结构时同时更新 ORM、模型注册和迁移。
- 沿用已有目录中的英文技术标识和业务名词，文件名与目录名不使用空格。

## 示例

- 题目查询与编辑：`backend/app/services/questions/queries.py`、`editing.py`、`publishing.py`。
- 导入分阶段处理：`backend/app/services/imports/stages/`。
- 试卷 API 与服务：`backend/app/api/papers.py`、`backend/app/services/papers/`。
- 新增模型的注册入口：`backend/app/models/__init__.py`。
