/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/ImportBatchEntity.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.Table;
import java.util.UUID;
import org.hibernate.annotations.Immutable;

/** import_batches 的读投影：审核可见性只需创建者。 */
@Entity
@Immutable
@Table(name = "import_batches")
public class ImportBatchEntity {
  @Id
  @Column(name = "id")
  UUID id;

  @Column(name = "created_by")
  UUID createdBy;

  /** JPA 需要的无参构造；实例只由查询加载。 */
  public ImportBatchEntity() {}

  public UUID getId() {
    return id;
  }

  public UUID getCreatedBy() {
    return createdBy;
  }
}
