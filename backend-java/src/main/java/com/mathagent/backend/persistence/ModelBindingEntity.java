/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/ModelBindingEntity.java）。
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
 * model_bindings 的读投影，对照 Python {@code app/models/model_binding.py}。
 *
 * <p>{@code parameters} 是 JSONB 原样透传：Python 在响应层用严格模型重新校验并补默认值， 那一步不在这里做（见 {@code
 * domain.BindingParameters}）。
 */
@Entity
@Immutable
@Table(name = "model_bindings")
public class ModelBindingEntity {
  @Id
  @Column(name = "id")
  UUID id;

  @Column(name = "purpose")
  String purpose;

  @Column(name = "provider_id")
  UUID providerId;

  @Column(name = "model_name")
  String modelName;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "parameters")
  JsonNode parameters;

  @Column(name = "config_version")
  int configVersion;

  /** PG enum model_binding_status_enum 的字符串映射。 */
  @Column(name = "status")
  String status;

  @Column(name = "embedding_namespace_state")
  String embeddingNamespaceState;

  @Column(name = "is_enabled")
  boolean enabled;

  @Column(name = "created_at")
  OffsetDateTime createdAt;

  @Column(name = "updated_at")
  OffsetDateTime updatedAt;

  /** JPA 需要的无参构造；实例只由查询加载。 */
  public ModelBindingEntity() {}

  public UUID getId() {
    return id;
  }

  public String getPurpose() {
    return purpose;
  }

  public UUID getProviderId() {
    return providerId;
  }

  public String getModelName() {
    return modelName;
  }

  public JsonNode getParameters() {
    return parameters;
  }

  public int getConfigVersion() {
    return configVersion;
  }

  public String getStatus() {
    return status;
  }

  public String getEmbeddingNamespaceState() {
    return embeddingNamespaceState;
  }

  public boolean isEnabled() {
    return enabled;
  }

  public OffsetDateTime getCreatedAt() {
    return createdAt;
  }

  public OffsetDateTime getUpdatedAt() {
    return updatedAt;
  }
}
