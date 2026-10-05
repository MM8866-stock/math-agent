/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelProviderProbeDto.java）。
 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import com.fasterxml.jackson.databind.annotation.JsonSerialize;
import java.time.OffsetDateTime;

/** 保存前试探测的请求与响应，对照 Python {@code ModelProviderProbeRequest/Response}。 */
public final class ModelProviderProbeDto {
  private ModelProviderProbeDto() {}

  /** 请求：地址、密钥与模型名；探测**不落库**。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Request(String apiUrl, String apiKey, String modelName) {}

  /**
   * 响应：状态、耗时、期望与实际维度、失败原因。
   *
   * <p>{@code responseDimension} 在维度不符时也要回报**真实维度** —— 调用方据此直接展示差异， 而不是只拿到一个失败结论。
   */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Response(
      String status,
      long latencyMs,
      @JsonSerialize(using = ModelProviderDto.PydanticTimestamp.class) OffsetDateTime testedAt,
      int expectedDimension,
      Integer responseDimension,
      String responseModel,
      String failureReason) {}
}
