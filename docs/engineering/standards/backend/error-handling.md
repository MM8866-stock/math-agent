# 错误处理

> 异常定义与映射在 `backend/app/utils/errors.py`，前端展示适配在 `frontend/src/lib/view-models/errors.ts`。`ErrorCode` HTTP 映射完整性、响应字段形状及前端引用合法性已由 `backend/tests/test_engineering_contracts.py` 强制，异常链 `from exc` 与禁止 `try-except-pass` 由 `backend/ruff.toml`（`B904`、`S110`）强制。

## 异常分级与边界

- **`BusinessError(code, message, details=None)`**：表达可预期的业务失败，由 `backend/app/main.py` 统一处理器转为 JSON 响应。`details` 只放前端确实需要的安全结构化字段。
- **`ValueError` / `RuntimeError` 等底层异常**：用于解析、客户端或内部不变量失败；仅在具有明确业务含义的边界捕获后，按 `raise BusinessError(...) from exc` 转换。
- **非统一包裹来源**：FastAPI 请求体校验错误仍可能返回原生 `{"detail": [...]}`，显式 `HTTPException` 维持 FastAPI 原样；未处理程序错误由 ASGI 运行时返回 500。消费端不得假设所有 HTTP 错误都经过 `BusinessError` 包裹。

## API 响应契约

`error_response()` 从请求上下文（`request.state.trace_id` / `request.state.request_id`）或后台任务 trace 上下文（`get_trace_id()`）读取编号，统一输出：

```json
{
  "error": {
    "code": "RESOURCE_NOT_FOUND",
    "message": "Question not found",
    "request_id": "<trace_id 或 null>",
    "trace_id": "<trace_id 或 null>",
    "details": {}
  }
}
```

## 不可机械替代的判断规则

- 区分输入错误、权限不足、资源缺失、状态冲突与内部故障，不用 `INTERNAL_ERROR` 笼统吞没可识别错误；并发版本冲突统一使用 `VERSION_CONFLICT`。
- 在路由或任务边界捕获异常时，先完成必要的事务回滚、任务终态记录或补偿，再对外抛出或收敛；仅在需要恢复/补偿/记终态的边界捕获异常。
- **对外信息安全边界**：客户端错误 `message` 与 `details` 严禁包含异常堆栈、SQL、服务器文件路径、上游响应正文、密钥或用户提交的敏感原值。
- 新增对用户可见的 `ErrorCode` 时，评估是否需在 `frontend/src/lib/view-models/errors.ts` 的 `messages` 中补充中文可执行提示。
