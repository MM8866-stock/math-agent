# 质量规范

> 本文说明后端开发的代码质量约定。

---

## 概览

- 后端静态检查使用 Ruff；CI 在 `backend/` 执行 `ruff check app/`。
- CI 还执行 `scripts/repository_preflight.py`、`scripts/check_docs.py`、`alembic upgrade head`、`alembic check`，以及离线认证/隔离基础设施契约单测、面试评测脚本单测与一组高价值后端契约 `pytest` 回归（完整清单以 `.github/workflows/ci.yml` 为准）；当前 CI 未配置独立的 Python 类型检查器。
- 修改业务代码、迁移、契约或权限逻辑时，按改动范围补充并运行对应的自动化验证，同时遵循根 `AGENTS.md` 的部署重启与联调验收要求。
- 代码应维持接口路由、业务服务、ORM 模型与接口结构、Celery 任务的职责边界；具体分层见 [后端目录结构](./directory-structure.md)。

---

## 禁止模式

- 在接口路由中堆叠跨多表的业务流程；复杂查询、状态变更和副作用协调应放入对应服务模块。
- 捕获宽泛异常后静默忽略、只返回成功，或把所有失败压成同一个业务错误码；这样会掩盖数据不一致和真实根因。
- 使用字符串拼接拼装包含用户输入的 SQL；参数化与租户/所有权授权要求见[安全规范](./security-guidelines.md)。
- 使用 `value or settings.SECRET` 处理可显式覆盖的凭据；这会把显式空值误认为“未提供”，从而回退读取真实秘密。
- 仅以同一批写入的 `created_at` 排序或断言 ORM 行；PostgreSQL 时间戳可能相同，必须增加稳定的业务次序或唯一键。
- 通过复制 ORM 模型、请求 schema 或错误码来绕过现有共用定义；重复定义会导致 API、数据库与任务代码逐步分叉。

---

## 必须遵循的约定

### 场景：秘密和环境变量覆盖必须保留显式空值

#### 1. 适用范围与触发条件

- 适用条件：后端代码为外部集成接受秘密、令牌、API 密钥、端点或来自环境配置的覆盖值。
- 适用于 `MinerUClient(token=...)` 等客户端构造函数、测试替身，以及可能回退读取 `settings` 的服务边界。

#### 2. 函数签名

- 构造函数覆盖值的处理方式：
  ```python
  def __init__(self, token: str | None = None):
      self.token = settings.SERVICE_TOKEN if token is None else token
  ```

#### 3. 约定

- `None` 表示“未提供覆盖值，读取环境配置”。
- `""` 表示“显式提供了空凭据，应按缺少凭据处理”。
- 空字符串或仅含空白字符的凭据，必须在发起 HTTP 请求、派发队列任务或调用付费外部服务之前报错。

#### 4. 校验与错误处理表

| 条件 | 必须采取的行为 |
|---|---|
| `token is None` 且 `settings.SERVICE_TOKEN` 已设置 | 使用环境配置中的令牌 |
| `token is None` 且 `settings.SERVICE_TOKEN` 为空 | 在发起 HTTP 请求前抛出该集成对应的“未配置令牌”错误 |
| `token == ""` 或仅含空白字符 | 在发起 HTTP 请求前抛出“未配置令牌”错误，不得回退读取 settings |
| `token` 非空 | 使用显式传入的令牌 |

#### 5. 正例、基准情况与反例

- 正例：生产代码使用 `MinerUClient()`，从 `backend/.env` 读取 `MINERU_TOKEN`。
- 基准情况：测试使用 `MinerUClient(token="fake-token")`，并检查请求头或模拟行为。
- 反例：构造函数使用了 `token or settings.MINERU_TOKEN`，导致测试传入 `MinerUClient(token="")` 时意外读取真实的 `.env` 令牌。

#### 6. 验证要求

- 修改凭据解析时，验证默认环境配置、显式有效覆盖、显式空值三种路径；空值路径不得发起 HTTP 请求、派发队列任务或调用付费服务，并在对应测试中锁定该边界。

#### 7. 错误写法与正确写法

错误写法：

```python
self.token = token or settings.MINERU_TOKEN
```

正确写法：

```python
self.token = settings.MINERU_TOKEN if token is None else token
```

---

## 验证要求

- 比较同一次 flush 创建的 ORM 行时，不得仅依赖 `created_at` 保证排序稳定。PostgreSQL 可能为一次 flush 中的多行赋相同时间戳；断言应增加主键、来源顺序等稳定的次级排序条件，或按待验证的业务标识比较记录。

---

## 代码审查清单

- 新增业务行为是否放在正确分层，接口请求/响应是否由 Pydantic 结构描述？
- 异常是否区分输入错误、权限错误、资源缺失、冲突和内部故障？对外消息是否安全？
- 异步会话、同步任务会话、提交/回滚和外部副作用的事务边界是否清楚？
- 修改模型后是否登记模型并检查 Alembic 迁移；是否保留历史迁移链？
- 外部调用的令牌、超时、重试和日志是否安全；显式空凭据是否会错误回退到环境秘密？
- 是否按仓库既定流程完成 Ruff、迁移元数据检查和必要的手工验证？
