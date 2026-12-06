# 质量规范

> 静态检查与离线契约门禁定义在 `backend/ruff.toml`、`backend/tests/test_engineering_contracts.py` 与 `.github/workflows/ci.yml`；本文仅保留静态工具无法替代的后端质量判断原则。

## 机械门禁分工

- **Ruff**（`backend/ruff.toml`，CI 运行 `ruff check app/`）：强制语法/未使用符号、裸 `except`（`E722`）、异常因果链（`B904`）、禁止 `try-except-pass`（`S110`）、禁止 SQL 字符串拼接（`S608`）、日志惰性占位符（`G`）、PEP 8 命名（`N`）与禁止业务代码 `print`（`T20`）。存量较分散的 `BLE001`/`N802`/`N811`/`N818` 可按需执行 `ruff check app/ --select BLE001,N802,N811,N818 --statistics` 跟踪清理。
- **离线契约单测**（`backend/tests/test_engineering_contracts.py`）：守护 `ErrorCode` HTTP 映射完整、前端错误码引用合法、`httpx`/`openai` 日志级别、ORM 模型全量登记与 Alembic 单 head。
- **其他 CI 门禁**：`scripts/repository_preflight.py`、`scripts/check_docs.py`、`alembic upgrade head && alembic check` 及后端契约回归（完整清单见 `.github/workflows/ci.yml`）。

## 静态检查覆盖不到的禁止模式

- **路由层堆叠编排**：跨多表事务、状态机流转与外部副作用协调应下沉到 `app/services/`，路由仅负责入参解析、鉴权依赖注入、调用服务与响应组装。
- **吞掉或压平业务错误**：不得捕获宽泛异常后静默返回成功，或将可识别的输入/权限/冲突错误统一压成 `INTERNAL_ERROR`。
- **显式空凭据错误回退环境变量**：接受外部令牌/密钥覆盖参数的构造函数（如 `MinerUClient(token=...)`）必须区分 `None`（读 `settings`）与显式 `""`/纯空白（立即在发请求前报错，禁止 `token or settings.XXX` 回退真实秘密，边界由 `backend/tests/test_mineru_client.py` 锁定）。
- **复制共享契约**：不得为绕开依赖而在模块内复制 ORM 模型、Pydantic schema 或错误码。
- **仅靠 `created_at` 排序或断言**：同一次 `flush()` 多行时间戳可能相同，须补主键或稳定业务序号。

## 改动审查要点

- 职责是否落在正确分层，API 输入输出是否由 `app/schemas/` 定义？
- 异步 HTTP 会话与同步 Celery 会话的提交/回滚及外部副作用补偿边界是否清晰？
- 外部调用超时、重试、空凭据与日志是否符合 [安全规范](./security-guidelines.md) 与 [日志规范](./logging-guidelines.md)？
- 是否按改动范围补充并执行了自动化验证，交付前是否按根 `AGENTS.md` 重启四服务验证？
