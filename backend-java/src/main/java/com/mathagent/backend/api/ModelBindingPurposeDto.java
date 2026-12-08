/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelBindingPurposeDto.java）。
 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import com.fasterxml.jackson.databind.annotation.JsonSerialize;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.UUID;

/**
 * 模型绑定列表响应，对照 Python {@code ModelBindingPurposeResponse} 及其嵌套结构。
 *
 * <p>字段顺序与 Python 声明顺序逐位对齐。三个可空的「当前/就绪/草稿」与 {@code latestRebuild} 都要 **输出 null**（Python 侧是 {@code
 * None}），不能靠 {@code NON_NULL} 省略。
 */
@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ModelBindingPurposeDto(
    String purpose,
    ModelBindingDto active,
    ModelBindingDto ready,
    ModelBindingDto draft,
    List<ModelBindingDto> versions,
    EmbeddingRebuildDto latestRebuild) {

  /** 对话绑定的已审批备用降级模型摘要，对照 Python {@code ModelBindingFallbackResponse}。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record ModelBindingFallbackDto(
      UUID bindingId,
      UUID providerId,
      String providerName,
      String modelName,
      @JsonSerialize(using = ModelProviderDto.PydanticTimestamp.class) OffsetDateTime approvedAt) {}

  /** 单个绑定版本，对照 Python {@code ModelBindingResponse}。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record ModelBindingDto(
      UUID id,
      String purpose,
      UUID providerId,
      String modelName,
      JsonNode parameters,
      int configVersion,
      String status,
      String namespaceState,
      boolean enabled,
      @JsonSerialize(using = ModelProviderDto.PydanticTimestamp.class) OffsetDateTime createdAt,
      @JsonSerialize(using = ModelProviderDto.PydanticTimestamp.class) OffsetDateTime updatedAt,
      ModelBindingFallbackDto fallback) {
    /** 兼容不带 fallback 的构造。 */
    public ModelBindingDto(
        UUID id,
        String purpose,
        UUID providerId,
        String modelName,
        JsonNode parameters,
        int configVersion,
        String status,
        String namespaceState,
        boolean enabled,
        OffsetDateTime createdAt,
        OffsetDateTime updatedAt) {
      this(
          id,
          purpose,
          providerId,
          modelName,
          parameters,
          configVersion,
          status,
          namespaceState,
          enabled,
          createdAt,
          updatedAt,
          null);
    }
  }

  /** 向量重建任务，对照 Python {@code EmbeddingRebuildResponse}；只有题目向量用途会带。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record EmbeddingRebuildDto(
      UUID id,
      UUID oldBindingId,
      UUID newBindingId,
      String status,
      int totalCount,
      int processedCount,
      int failedCount,
      double progress,
      String currentError,
      boolean cancelRequested,
      int retryCount,
      @JsonSerialize(using = ModelProviderDto.PydanticTimestamp.class) OffsetDateTime startedAt,
      @JsonSerialize(using = ModelProviderDto.PydanticTimestamp.class)
          OffsetDateTime completedAt) {}
}
