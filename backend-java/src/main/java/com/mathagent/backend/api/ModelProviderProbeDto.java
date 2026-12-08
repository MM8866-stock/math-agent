/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelProviderProbeDto.java）。
 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import com.fasterxml.jackson.databind.annotation.JsonSerialize;
import java.time.OffsetDateTime;
import java.util.Map;
import java.util.UUID;

/** 保存前试探测的请求与响应，对照 Python {@code ModelProviderProbeRequest/Response}。 */
public final class ModelProviderProbeDto {
  private ModelProviderProbeDto() {}

  /** 请求：地址、可选密钥、模型名、探测类型、协议风格、自定义请求头与可选服务商 ID；探测**不落库**。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Request(
      String apiUrl,
      String apiKey,
      String modelName,
      String probeKind,
      String apiStyle,
      Map<String, String> headers,
      UUID providerId) {
    /** 兼容旧版 3 参数构造（默认 embedding + chat_completions）。 */
    public Request(String apiUrl, String apiKey, String modelName) {
      this(apiUrl, apiKey, modelName, "embedding", "chat_completions", null, null);
    }
  }

  /**
   * 响应：探测类型、状态、耗时、期望与实际维度、失败原因。
   *
   * <p>{@code responseDimension} 在维度不符时也要回报**真实维度** —— 调用方据此直接展示差异， 而不是只拿到一个失败结论。
   */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Response(
      String probeKind,
      String status,
      long latencyMs,
      @JsonSerialize(using = ModelProviderDto.PydanticTimestamp.class) OffsetDateTime testedAt,
      int expectedDimension,
      Integer responseDimension,
      String responseModel,
      String failureReason) {}
}
