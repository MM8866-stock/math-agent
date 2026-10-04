/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/python/RpcCallContext.java）。
 */
package com.mathagent.backend.integration.python;

import com.mathagent.backend.security.InvalidTokenException;
import java.util.UUID;
import java.util.regex.Pattern;

/**
 * 一次只读 RPC 调用携带的原始 Bearer 与入口生成的关联 ID。
 *
 * <p>Bearer 原样透传（Python 侧独立鉴权），不解析、不重签、不注入角色或用户 ID；关联 ID 只允许有界安全字符集。
 */
public record RpcCallContext(String authorization, String requestId) {
  // Bearer 只允许有界安全字符集，长度上限 4096。
  private static final Pattern BEARER = Pattern.compile("Bearer [A-Za-z0-9._~+/=-]{1,4096}");
  // 关联 ID 只允许有界安全字符集，避免把任意请求头透传给 Python。
  private static final Pattern REQUEST_ID = Pattern.compile("[A-Za-z0-9][A-Za-z0-9_.-]{0,127}");

  /** 紧凑构造器：校验 Bearer 形状与关联 ID 字符集，不合法直接拒绝。 */
  public RpcCallContext {
    if (authorization == null || !BEARER.matcher(authorization).matches()) {
      throw new InvalidTokenException("Missing or malformed Authorization header");
    }
    if (requestId == null || !REQUEST_ID.matcher(requestId).matches()) {
      throw new IllegalArgumentException("RPC_REQUEST_ID");
    }
  }

  /** 入口生成：合法 X-Request-ID 优先，否则本入口生成有界标识符。 */
  public static RpcCallContext from(String authorization, String inboundRequestId) {
    String requestId =
        inboundRequestId != null && REQUEST_ID.matcher(inboundRequestId).matches()
            ? inboundRequestId
            : UUID.randomUUID().toString();
    return new RpcCallContext(authorization, requestId);
  }
}
