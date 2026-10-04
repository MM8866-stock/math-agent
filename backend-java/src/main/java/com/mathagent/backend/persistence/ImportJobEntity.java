/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/ImportJobEntity.java）。
 */
package com.mathagent.backend.persistence;

import com.fasterxml.jackson.databind.JsonNode;
import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.Table;
import java.util.UUID;
import org.hibernate.annotations.Immutable;
import org.hibernate.annotations.JdbcTypeCode;
import org.hibernate.type.SqlTypes;

/** import_jobs 的读投影：审核可见性只读任务类型、状态与三个阶段 JSONB。 */
@Entity
@Immutable
@Table(name = "import_jobs")
public class ImportJobEntity {
  @Id
  @Column(name = "id")
  UUID id;

  @Column(name = "batch_id")
  UUID batchId;

  @Column(name = "paper_id")
  UUID paperId;

  /** PG enum import_job_type_enum 的字符串映射。 */
  @Column(name = "job_type")
  String jobType;

  /** PG enum import_job_status_enum 的字符串映射。 */
  @Column(name = "status")
  String status;

  @Column(name = "cancel_requested")
  Boolean cancelRequested;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "stage_inputs")
  JsonNode stageInputs;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "stage_states")
  JsonNode stageStates;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "stage_outputs")
  JsonNode stageOutputs;

  /** JPA 需要的无参构造；实例只由查询加载。 */
  public ImportJobEntity() {}

  public UUID getId() {
    return id;
  }

  public UUID getBatchId() {
    return batchId;
  }

  public UUID getPaperId() {
    return paperId;
  }

  public String getJobType() {
    return jobType;
  }

  public String getStatus() {
    return status;
  }

  public Boolean getCancelRequested() {
    return cancelRequested;
  }

  public JsonNode getStageInputs() {
    return stageInputs;
  }

  public JsonNode getStageStates() {
    return stageStates;
  }

  public JsonNode getStageOutputs() {
    return stageOutputs;
  }
}
