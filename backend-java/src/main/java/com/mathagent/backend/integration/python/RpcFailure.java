/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/python/RpcFailure.java）。
 */
package com.mathagent.backend.integration.python;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;

/** 已映射为 HTTP 的 RPC 失败；由 ApiErrors 统一写出，绝不透传上游原文。 */
public final class RpcFailure extends RuntimeException {
  private final transient int httpStatus;
  private final transient Map<String, Object> body;

  /** 包装已映射好的状态码与响应体；构造时复制并冻结 body。 */
  public RpcFailure(int httpStatus, Map<String, Object> body) {
    super("RPC request failed");
    this.httpStatus = httpStatus;
    this.body = Collections.unmodifiableMap(new LinkedHashMap<>(body));
  }

  /** 返回映射后的 HTTP 状态码。 */
  public int httpStatus() {
    return httpStatus;
  }

  /** 返回不可变的错误响应体。 */
  public Map<String, Object> body() {
    return body;
  }

  @Override
  public synchronized Throwable fillInStackTrace() {
    // 不记录上游堆栈，避免日志夹带地址/连接串。
    return this;
  }
}
