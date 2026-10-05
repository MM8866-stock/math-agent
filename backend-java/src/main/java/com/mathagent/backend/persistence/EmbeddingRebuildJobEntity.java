/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/EmbeddingRebuildJobEntity.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.Table;
import java.math.BigDecimal;
import java.time.OffsetDateTime;
import java.util.UUID;
import org.hibernate.annotations.Immutable;

/**
 * embedding_rebuild_jobs 的读投影，对照 Python {@code app/models/embedding_rebuild_job.py}。
 *
 * <p>{@code progress} 库里是 {@code Numeric(5,4)}，响应里是 float —— Python 侧显式 {@code
 * float(rebuild.progress)}，这里同样转换，避免 BigDecimal 序列化成 {@code 0.0000} 而 Python 给 {@code 0.0}。
 */
@Entity
@Immutable
@Table(name = "embedding_rebuild_jobs")
public class EmbeddingRebuildJobEntity {
  @Id
  @Column(name = "id")
  UUID id;

  @Column(name = "old_binding_id")
  UUID oldBindingId;

  @Column(name = "new_binding_id")
  UUID newBindingId;

  @Column(name = "status")
  String status;

  @Column(name = "total_count")
  int totalCount;

  @Column(name = "processed_count")
  int processedCount;

  @Column(name = "failed_count")
  int failedCount;

  @Column(name = "progress")
  BigDecimal progress;

  @Column(name = "current_error")
  String currentError;

  @Column(name = "cancel_requested")
  boolean cancelRequested;

  @Column(name = "retry_count")
  int retryCount;

  @Column(name = "started_at")
  OffsetDateTime startedAt;

  @Column(name = "completed_at")
  OffsetDateTime completedAt;

  @Column(name = "created_at")
  OffsetDateTime createdAt;

  /** JPA 需要的无参构造；实例只由查询加载。 */
  public EmbeddingRebuildJobEntity() {}

  public UUID getId() {
    return id;
  }

  public UUID getOldBindingId() {
    return oldBindingId;
  }

  public UUID getNewBindingId() {
    return newBindingId;
  }

  public String getStatus() {
    return status;
  }

  public int getTotalCount() {
    return totalCount;
  }

  public int getProcessedCount() {
    return processedCount;
  }

  public int getFailedCount() {
    return failedCount;
  }

  public BigDecimal getProgress() {
    return progress;
  }

  public String getCurrentError() {
    return currentError;
  }

  public boolean isCancelRequested() {
    return cancelRequested;
  }

  public int getRetryCount() {
    return retryCount;
  }

  public OffsetDateTime getStartedAt() {
    return startedAt;
  }

  public OffsetDateTime getCompletedAt() {
    return completedAt;
  }

  public OffsetDateTime getCreatedAt() {
    return createdAt;
  }
}
