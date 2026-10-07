/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelProviderModelsDto.java）。
 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import com.fasterxml.jackson.databind.annotation.JsonSerialize;
import java.time.OffsetDateTime;
import java.util.List;

/**
 * 模型发现响应，对照 Python {@code ModelProviderModelsResponse} 与 {@code ModelProviderModelItem}。
 *
 * <p>发现是**尽力而为**的辅助能力：不少自建网关没有 {@code /models}，或要求与业务请求不同的权限。 失败只回报原因，界面仍允许手工填写模型名 —— 所以这里的失败是 200
 * 而不是错误码。
 */
public final class ModelProviderModelsDto {
  private ModelProviderModelsDto() {}

  /** 发现结果：状态、耗时、模型列表、是否被截断与失败原因。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Response(
      String status,
      long latencyMs,
      @JsonSerialize(using = ModelProviderDto.PydanticTimestamp.class) OffsetDateTime fetchedAt,
      List<Item> models,
      boolean truncated,
      String failureReason) {}

  /**
   * 单个模型发现项；**不含任何密钥或敏感请求头**。
   *
   * <p>字段顺序与 Python 的声明顺序逐位对齐，能力位默认值与 Python 一致。
   */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Item(
      String id,
      String ownedBy,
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
      String source) {

    /** 只带标识与归属方的最小项，其余取 Python 的默认值。 */
    public static Item minimal(String id, String ownedBy) {
      return new Item(
          id,
          ownedBy,
          null,
          null,
          8192,
          4096,
          List.of("off"),
          null,
          false,
          true,
          false,
          null,
          null,
          false,
          false,
          true,
          false,
          new com.fasterxml.jackson.databind.ObjectMapper().createObjectNode(),
          "remote");
    }
  }
}
