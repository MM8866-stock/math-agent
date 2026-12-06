# 数据库规范

> 本文只保留无法由 ORM/Alembic 自动捕获的数据库边界与命名约定。模型登记与单一迁移 head 已由 `backend/tests/test_engineering_contracts.py` 和 CI 的 `alembic check` 机械强制。

## 会话与事务边界

- FastAPI 请求使用异步 `AsyncSession` / asyncpg，由 `get_async_session` 在请求正常结束时提交、异常时回滚；Celery 任务使用同步 `Session` / psycopg2，不在同步任务内自管事件循环。
- 单个业务动作同时涉及数据库与文件存储、消息队列或外部 API 时，必须明确哪些副作用可随事务回滚、哪些需要补偿或幂等重放。

## 查询与写入

- 统一使用 SQLAlchemy 2.x `select()` 与绑定参数（禁止字符串拼接 SQL，由 `backend/ruff.toml` 的 `S608` 拦截）；写入后需要主键或数据库生成值时使用 `flush()`。
- **稳定排序**：PostgreSQL 为同一次 `flush()` 写入的多行可能赋予相同 `created_at`，分页查询与测试断言不得仅依赖 `created_at` 排序，须补主键或业务序号作为次级排序键。
- 涉及集合读取或批量写入时优先批量查询/写入，避免循环逐行往返数据库；使用 PostgreSQL 专属能力（JSONB、向量、GIN、部分索引）时在迁移中显式表达。

## 迁移与验证

- 迁移文件位于 `backend/alembic/versions/`，保持单一连续 head。修改 ORM 后先 `alembic revision --autogenerate`，再**人工审查**默认值、约束、索引、数据回填与 `downgrade()`；不可逆数据变更须在迁移说明中标明，不得写假装能恢复数据的空降级。
- 校验迁移只在 CI 或显式隔离的临时数据库执行（均从 `backend/` 运行），**不得擅自将开发分支迁移应用到本机共享数据库**：

```bash
.venv/bin/python -m alembic revision --autogenerate -m "describe_change"
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m alembic check
```

- 出现元数据与迁移不一致时定位真实差异，不得通过删除模型注册、修改历史已合并迁移或跳过检查掩盖问题。

## 命名约定（新增对象）

- 表名、字段名、枚举名与约束/索引名统一小写 `snake_case`；外键以 `<实体>_id` 命名。
- 索引/约束前缀：普通索引 `idx_<table>_<columns_or_purpose>`、唯一约束/索引 `uq_<table>_<columns_or_purpose>`、具名外键 `fk_<table>_<column>`。复合索引列顺序应匹配实际过滤与排序路径；不为统一风格而重命名既有线上对象。
