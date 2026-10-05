/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelProviderDto.java）。 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import com.fasterxml.jackson.databind.annotation.JsonSerialize;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * 模型提供方列表响应，对照 Python {@code ModelProviderResponse} 与 {@code ModelProviderModelResponse}。
 *
 * <p>字段顺序与 Python 的声明顺序逐位对齐，便于逐字节比对。**不含明文密钥**：{@code keyMask} 是库里存的展示掩码， {@code headerMasks} 一律是
 * {@code ****}，{@code hasApiKey} 只说明「有没有配」，不回传内容。
 */
@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ModelProviderDto(
    UUID id,
    String name,
    String providerType,
    String apiUrl,
    boolean enabled,
    boolean hasApiKey,
    String keyMask,
    String connectionStatus,
    @JsonSerialize(using = PaperDto.PythonTimestamp.class) OffsetDateTime lastConnectionTestedAt,
    int version,
    @JsonSerialize(using = PaperDto.PythonTimestamp.class) OffsetDateTime createdAt,
    @JsonSerialize(using = PaperDto.PythonTimestamp.class) OffsetDateTime updatedAt,
    String apiStyle,
    List<Model> models,
    List<String> headerNames,
    Map<String, String> headerMasks) {

  /**
   * 提供方下的模型条目，对照 Python {@code ModelProviderModelResponse}。
   *
   * <p>{@code capabilities} 直接用 {@link JsonNode} 透传，避免 Map 转换把数字变成另一种装箱类型； {@code supportsImages} /
   * {@code supportsDocuments} 是可空的，null 表示服务商未声明，不能折叠成 false。
   */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Model(
      String id,
      String displayName,
      String alias,
      int contextWindow,
      int maxOutputTokens,
      List<String> thinkingLevels,
      String defaultThinkingLevel,
      boolean supportsReasoning,
      boolean supportsChat,
      boolean supportsEmbeddings,
      Boolean supportsImages,
      Boolean supportsDocuments,
      boolean supportsTools,
      boolean supportsStructuredOutput,
      boolean supportsTemperature,
      boolean availableForSubagents,
      JsonNode capabilities,
      String source,
      String inputPrice,
      String outputPrice,
      @JsonSerialize(using = PaperDto.PythonTimestamp.class) OffsetDateTime priceUpdatedAt) {}
}
