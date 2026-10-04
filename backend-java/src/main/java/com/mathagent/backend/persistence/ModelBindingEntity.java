/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/ModelBindingEntity.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.Table;
import java.util.UUID;
import org.hibernate.annotations.Immutable;

/** model_bindings 的读投影：相似题查询只读用途、状态、向量版本与命名空间状态。 */
@Entity
@Immutable
@Table(name = "model_bindings")
public class ModelBindingEntity {
  @Id
  @Column(name = "id")
  UUID id;

  @Column(name = "purpose")
  String purpose;

  /** PG enum model_binding_status_enum 的字符串映射。 */
  @Column(name = "status")
  String status;

  @Column(name = "embedding_version")
  String embeddingVersion;

  @Column(name = "embedding_namespace_state")
  String embeddingNamespaceState;

  /** JPA 需要的无参构造；实例只由查询加载。 */
  public ModelBindingEntity() {}

  public UUID getId() {
    return id;
  }

  public String getPurpose() {
    return purpose;
  }

  public String getStatus() {
    return status;
  }

  public String getEmbeddingVersion() {
    return embeddingVersion;
  }

  public String getEmbeddingNamespaceState() {
    return embeddingNamespaceState;
  }
}
