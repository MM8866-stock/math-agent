/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/security/InvalidTokenException.java）。
 */
package com.mathagent.backend.security;

/** 令牌无法成立（缺失、过期、签名或声明非法）时抛出，统一映射为 401 INVALID_TOKEN。 */
public final class InvalidTokenException extends RuntimeException {
  /** 携带已审定的静态诊断消息；调用方据此写出 401 响应。 */
  public InvalidTokenException(String message) {
    super(message);
  }
}
