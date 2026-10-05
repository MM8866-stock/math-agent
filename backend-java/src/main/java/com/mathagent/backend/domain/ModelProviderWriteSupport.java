/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/domain/ModelProviderWriteSupport.java）。
 */
package com.mathagent.backend.domain;

import java.util.List;

/** 模型提供方写路径共用的常量。 */
public final class ModelProviderWriteSupport {
  /** 思考级别枚举，与 Python {@code THINKING_LEVELS} 一致。 */
  public static final List<String> THINKING_LEVELS =
      List.of("off", "minimal", "low", "medium", "high", "xhigh", "max");

  /** 旧版便捷入口落成的向量模型来源标记。 */
  public static final String LEGACY_SOURCE = "legacy";

  private ModelProviderWriteSupport() {}
}
