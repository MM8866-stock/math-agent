/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/ModelProviderModelEntity.java）。
 */
package com.mathagent.backend.persistence;

import com.fasterxml.jackson.databind.JsonNode;
import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.Table;
import java.time.OffsetDateTime;
import java.util.UUID;
import org.hibernate.annotations.Immutable;
import org.hibernate.annotations.JdbcTypeCode;
import org.hibernate.type.SqlTypes;

/**
 * model_provider_models 的读投影，对照 Python {@code app/models/model_provider_model.py}。
 *
 * <p>两个可空能力位（{@code supportsImages} / {@code supportsDocuments}）在 Python 侧是 {@code bool | None}，
 * 三态要原样回传，不能折叠成 false。单价列存微元（micros），响应里另经 {@code format_price} 转成字符串。
 */
@Entity
@Immutable
@Table(name = "model_provider_models")
public class ModelProviderModelEntity {
  @Id
  @Column(name = "id")
  UUID id;

  @Column(name = "provider_id")
  UUID providerId;

  /** 服务商侧的模型标识，响应字段名是 {@code id}。 */
  @Column(name = "model_id")
  String modelId;

  @Column(name = "display_name")
  String displayName;

  @Column(name = "alias")
  String alias;

  @Column(name = "context_window")
  int contextWindow;

  @Column(name = "max_output_tokens")
  int maxOutputTokens;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "thinking_levels")
  JsonNode thinkingLevels;

  @Column(name = "default_thinking_level")
  String defaultThinkingLevel;

  @Column(name = "supports_reasoning")
  boolean supportsReasoning;

  @Column(name = "supports_chat")
  boolean supportsChat;

  @Column(name = "supports_embeddings")
  boolean supportsEmbeddings;

  /** 三态：null 表示服务商未声明。 */
  @Column(name = "supports_images")
  Boolean supportsImages;

  /** 三态：null 表示服务商未声明。 */
  @Column(name = "supports_documents")
  Boolean supportsDocuments;

  @Column(name = "supports_tools")
  boolean supportsTools;

  @Column(name = "supports_structured_output")
  boolean supportsStructuredOutput;

  @Column(name = "supports_temperature")
  boolean supportsTemperature;

  @Column(name = "available_for_subagents")
  boolean availableForSubagents;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "capabilities")
  JsonNode capabilities;

  /** {@code remote | cache | custom | legacy}；响应里比输入多一个 {@code cache}。 */
  @Column(name = "source")
  String source;

  @Column(name = "input_price_per_mtok_micros")
  Integer inputPriceMicros;

  @Column(name = "output_price_per_mtok_micros")
  Integer outputPriceMicros;

  @Column(name = "price_updated_at")
  OffsetDateTime priceUpdatedAt;

  @Column(name = "created_at")
  OffsetDateTime createdAt;

  /** JPA 需要的无参构造；实例只由查询加载。 */
  public ModelProviderModelEntity() {}

  public UUID getId() {
    return id;
  }

  public UUID getProviderId() {
    return providerId;
  }

  public String getModelId() {
    return modelId;
  }

  public String getDisplayName() {
    return displayName;
  }

  public String getAlias() {
    return alias;
  }

  public int getContextWindow() {
    return contextWindow;
  }

  public int getMaxOutputTokens() {
    return maxOutputTokens;
  }

  public JsonNode getThinkingLevels() {
    return thinkingLevels;
  }

  public String getDefaultThinkingLevel() {
    return defaultThinkingLevel;
  }

  public boolean isSupportsReasoning() {
    return supportsReasoning;
  }

  public boolean isSupportsChat() {
    return supportsChat;
  }

  public boolean isSupportsEmbeddings() {
    return supportsEmbeddings;
  }

  public Boolean getSupportsImages() {
    return supportsImages;
  }

  public Boolean getSupportsDocuments() {
    return supportsDocuments;
  }

  public boolean isSupportsTools() {
    return supportsTools;
  }

  public boolean isSupportsStructuredOutput() {
    return supportsStructuredOutput;
  }

  public boolean isSupportsTemperature() {
    return supportsTemperature;
  }

  public boolean isAvailableForSubagents() {
    return availableForSubagents;
  }

  public JsonNode getCapabilities() {
    return capabilities;
  }

  public String getSource() {
    return source;
  }

  public Integer getInputPriceMicros() {
    return inputPriceMicros;
  }

  public Integer getOutputPriceMicros() {
    return outputPriceMicros;
  }

  public OffsetDateTime getPriceUpdatedAt() {
    return priceUpdatedAt;
  }

  public OffsetDateTime getCreatedAt() {
    return createdAt;
  }
}
