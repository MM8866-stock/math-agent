/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ReviewPolicyDto.java）。 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import java.math.BigDecimal;
import java.util.List;

/**
 * 审核策略响应，对照 Python {@code ReviewPolicyResponse}。
 *
 * <p>比例字段在 Python 侧由 {@code PlainSerializer} 序列化成 float（{@code Decimal("0.9500")} → {@code 0.95}），
 * 因此这里用 double 而不是 BigDecimal —— 用 BigDecimal 会输出 {@code 0.9500}，与 Python 不一致。
 */
@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ReviewPolicyDto(
    boolean autoApproveEnabled,
    double autoApproveMinConfidence,
    double provisionalMinConfidence,
    double randomSampleRate,
    double similarCandidateThreshold,
    double autoDuplicateThreshold,
    int version) {

  /** 按 Python 字段顺序把五个比例与开关装配成响应。 */
  public static ReviewPolicyDto of(int version, boolean enabled, List<BigDecimal> ratios) {
    return new ReviewPolicyDto(
        enabled,
        ratios.get(0).doubleValue(),
        ratios.get(1).doubleValue(),
        ratios.get(2).doubleValue(),
        ratios.get(3).doubleValue(),
        ratios.get(4).doubleValue(),
        version);
  }
}
