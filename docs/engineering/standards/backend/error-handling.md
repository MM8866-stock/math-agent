# 错误处理

> 本文记录后端异常如何转换成稳定的业务响应。

## 概览

业务层通过 `BusinessError` 表达可预期的业务失败，`ErrorCode` 是前后端共同使用的稳定错误标识。FastAPI 入口在 `backend/app/main.py` 注册业务异常处理器；未处理的程序错误仍由 FastAPI/ASGI 运行时处理，不会自动变成业务错误响应。

## 错误类型

- `BusinessError(code, message, details=None)`：预期的业务失败。`code` 决定默认 HTTP 状态，`message` 用于解释错误，`details` 只放前端确实需要的安全结构化信息。
- `ErrorCode`：定义于 `backend/app/utils/errors.py`，例如 `RESOURCE_NOT_FOUND`（404）、`VERSION_CONFLICT`（409）、`VALIDATION_ERROR`（400）和 `INTERNAL_ERROR`（500）。新增错误码时同步补充 `_ERROR_HTTP_STATUS` 映射及前端错误展示。
- `ValueError`、`RuntimeError` 等：用于底层解析、客户端或内部不变量失败。只有在有明确业务含义的边界捕获后，才转换为 `BusinessError`。
- FastAPI 自带的请求校验错误仍可能返回原生 `{"detail": [...]}` 格式；显式抛出的 `HTTPException` 也遵循 FastAPI 原有响应形式。不要假设每种 HTTP 错误都使用统一业务包裹。

## 错误处理模式

- 能预期的输入错误、资源缺失、权限不足、状态冲突，直接抛出准确的 `BusinessError`，不要用宽泛的 `INTERNAL_ERROR` 替代可识别错误。
- 在路由或任务边界捕获底层异常时，应先完成必要的回滚、终态记录或补偿，再转换为安全的业务错误；保留异常因果链，例如 `raise BusinessError(...) from exc`。
- 不要捕获异常后静默继续，也不要把所有异常都映射成同一响应。仅在确实需要恢复、补偿或记录任务失败的边界捕获异常。
- FastAPI 数据库依赖 `get_async_session` 在正常结束时提交，在异常时回滚并重新抛出。若用例必须自行提交或跨会话运行，应明确事务所有者，避免重复提交造成部分成功。
- 客户端错误只返回可安全展示的说明；异常堆栈、SQL、文件路径、上游响应正文和秘密不得放进响应。

## API 错误响应

`BusinessError` 经统一处理器转成以下形状，HTTP 状态码按 `ErrorCode` 映射；`details` 可省略，`request_id` 在当前请求状态未提供时为 `null`：

~~~json
{
  "error": {
    "code": "RESOURCE_NOT_FOUND",
    "message": "Question not found",
    "request_id": null,
    "details": {}
  }
}
~~~

由 `backend/app/utils/errors.py` 的 `error_response` 负责构造结构。前端错误适配位于 `frontend/src/lib/view-models/errors.ts`。新增或修改错误码时检查两端是否仍匹配，不要只改一端。

## 常见问题

- 不要把并发版本冲突当成普通输入错误；使用 `VERSION_CONFLICT`，前端据此提示刷新。
- 不要把字段校验内容原样塞进用户提示或日志；确认没有回显凭据、用户提交的敏感值。
- `request_id` 是响应契约字段，但当前应用没有统一请求 ID 中间件；未设置时会是 `null`，不要依赖它一定可用于日志检索。
