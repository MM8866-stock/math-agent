# 质量规范

> 本文说明后端开发的代码质量约定。

---

## 概览

<!--
在此记录项目的代码质量约定。

需要说明：
- 哪些模式是禁止的？
- 项目执行哪些 lint 规则？
- 有哪些验证要求？
- 代码审查遵循什么标准？
-->

（待项目补充）

---

## 禁止模式

<!-- 记录不得使用的模式及其原因 -->

（待项目补充）

---

## 必须遵循的约定

<!-- 始终必须采用的实现模式 -->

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

- 外部客户端的单元测试必须覆盖显式空凭据。
- 断言内容：客户端不得发出 HTTP 请求，且须在任何付费或外部副作用发生前抛出预期的业务错误。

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

<!-- 说明预期的验证范围 -->

- 比较同一次 flush 创建的 ORM 行时，不得仅依赖 `created_at` 保证排序稳定。PostgreSQL 可能为一次 flush 中的多行赋相同时间戳；断言应增加主键、来源顺序等稳定的次级排序条件，或按待验证的业务标识比较记录。

---

## 代码审查清单

<!-- 说明审查者需要检查的内容 -->

（待项目补充）
