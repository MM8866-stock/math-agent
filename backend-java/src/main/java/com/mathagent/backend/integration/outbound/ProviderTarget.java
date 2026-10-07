/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/outbound/ProviderTarget.java）。
 */
package com.mathagent.backend.integration.outbound;

import java.util.List;

/**
 * 一次解析完成的出站目标，对照 Python {@code ValidatedTarget} 的公网部分。
 *
 * <p>{@code addresses} 是**全部** DNS 答案的归一形式；出站时必须只连这些地址，不能重新解析 —— 否则二次解析可能拿到别的地址，准入就白做了。
 */
public record ProviderTarget(String apiUrl, String hostname, int port, List<String> addresses) {

  /** 公网提供方固定走 443。 */
  public static final int PUBLIC_PORT = 443;

  /** 目标的稳定引用：公网目标就是规范化后的地址本身。 */
  public String reference() {
    return apiUrl;
  }
}
