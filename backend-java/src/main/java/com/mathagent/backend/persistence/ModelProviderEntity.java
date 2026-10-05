/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/ModelProviderEntity.java）。
 */
package com.mathagent.backend.persistence;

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
 * model_providers 的读投影，对照 Python {@code app/models/model_provider.py}。
 *
 * <p>密钥与自定义请求头都以密文存储：{@code headersCiphertext} 与 {@code apiKeyCiphertext} 是 Fernet 令牌， 只有 {@code
 * apiKeyMask} 是可直接回传的展示掩码。本切片只读，写路径留给后续 J3-1 切片。
 */
@Entity
@Immutable
@Table(name = "model_providers")
public class ModelProviderEntity {
  @Id
  @Column(name = "id")
  UUID id;

  @Column(name = "display_name")
  String displayName;

  @Column(name = "provider_type")
  String providerType;

  @Column(name = "api_base_url")
  String apiBaseUrl;

  @Column(name = "api_style")
  String apiStyle;

  /** Fernet 密文，明文是「按 key 排序的 JSON 对象」。 */
  @JdbcTypeCode(SqlTypes.VARBINARY)
  @Column(name = "headers_ciphertext")
  byte[] headersCiphertext;

  /** Fernet 密文；为空表示该提供方没有配密钥。 */
  @JdbcTypeCode(SqlTypes.VARBINARY)
  @Column(name = "api_key_ciphertext")
  byte[] apiKeyCiphertext;

  @Column(name = "api_key_mask")
  String apiKeyMask;

  @Column(name = "is_enabled")
  boolean enabled;

  @Column(name = "connection_status")
  String connectionStatus;

  @Column(name = "last_connection_tested_at")
  OffsetDateTime lastConnectionTestedAt;

  @Column(name = "version")
  int version;

  @Column(name = "created_at")
  OffsetDateTime createdAt;

  @Column(name = "updated_at")
  OffsetDateTime updatedAt;

  /** JPA 需要的无参构造；实例只由查询加载。 */
  public ModelProviderEntity() {}

  public UUID getId() {
    return id;
  }

  public String getDisplayName() {
    return displayName;
  }

  public String getProviderType() {
    return providerType;
  }

  public String getApiBaseUrl() {
    return apiBaseUrl;
  }

  public String getApiStyle() {
    return apiStyle;
  }

  public byte[] getHeadersCiphertext() {
    return headersCiphertext;
  }

  public byte[] getApiKeyCiphertext() {
    return apiKeyCiphertext;
  }

  public String getApiKeyMask() {
    return apiKeyMask;
  }

  public boolean isEnabled() {
    return enabled;
  }

  public String getConnectionStatus() {
    return connectionStatus;
  }

  public OffsetDateTime getLastConnectionTestedAt() {
    return lastConnectionTestedAt;
  }

  public int getVersion() {
    return version;
  }

  public OffsetDateTime getCreatedAt() {
    return createdAt;
  }

  public OffsetDateTime getUpdatedAt() {
    return updatedAt;
  }
}
