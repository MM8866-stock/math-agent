# 日志规范

> 日志格式化与 trace 注入实现在 `backend/app/utils/tracing_logging.py`（统一追加 `[trace=... task=... stage=...]`，异常只保留类型与堆栈位置）。惰性占位符（`G`）与禁止业务 `print`（`T20`）由 `backend/ruff.toml` 强制，`httpx`/`httpcore`/`openai` 日志级别 `>= WARNING` 由 `backend/tests/test_engineering_contracts.py` 锁定。

## 级别与记录内容

- 统一使用 `logging.getLogger(__name__)`；可选本机日志平台配置见 [本机日志平台使用指南](../../../guides/本机日志平台使用指南.md)，宿主日志目录见 `.runtime/logs/`。
- `DEBUG`：仅用于本地定位细节，仍须遵守脱敏边界。
- `INFO`：记录关键业务动作与外部调用安全摘要（服务角色/模型名、状态码、提示词版本与哈希、字符数、令牌用量、耗时、供应商请求编号、稳定业务 ID）；避免在高频循环中逐条输出。
- `WARNING`：可恢复异常、重试或降级（如队列派发失败待对账补偿）。
- `ERROR` / `logger.exception`：需要排查的失败，仅在能补充上下文或处理终态的边界记录；不要在多个层级重复打印同一异常。
- 后台任务重试、续跑和对账沿用任务持久化 trace；HTTP 访问日志只记路由模板，不记查询串、路径参数或未知路径原文。

## 严禁写入日志的内容（安全红线）

- API Key、JWT、密码、Cookie、授权头、Fernet 密钥及其他秘密。
- 预签名上传/下载 URL 的完整查询参数（不得调低 `httpx` / `httpcore` / `openai` logger 级别）。
- 完整提示词、模型响应、上传文件内容、未经清理的用户输入以及可能包含这些数据的上游响应正文。
- **不可信异常边界**：当异常来源不可信或消息可能携带请求 URL / 上游响应体时，只记录异常类型、状态码和内部对象 ID，**禁止直接附加 `exc_info=True`**。日志不得成为绕过 [安全规范](./security-guidelines.md) 的数据出口。
