/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/AuditEventEntity.java）。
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

/** audit_events 的读投影（append-only）。只读；JSONB 用 JsonNode 走真实 jsonb 读取路径。 */
@Entity
@Immutable
@Table(name = "audit_events")
public class AuditEventEntity {
  @Id
  @Column(name = "id")
  UUID id;

  @Column(name = "entity_type")
  String entityType;

  @Column(name = "entity_id")
  UUID entityId;

  @Column(name = "action")
  String action;

  @Column(name = "actor_user_id")
  UUID actorUserId;

  @Column(name = "actor_role")
  String actorRole;

  // JSONB 列：变更内容用 JsonNode 走真实 jsonb 读取路径。
  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "changes")
  JsonNode changes;

  @Column(name = "reason")
  String reason;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "evidence")
  JsonNode evidence;

  // 关联题目与试卷二选一，审计查询按其中之一命中。
  @Column(name = "question_id")
  UUID questionId;

  @Column(name = "paper_id")
  UUID paperId;

  @Column(name = "created_at")
  OffsetDateTime createdAt;

  /** JPA 需要的无参构造；实例只由查询加载，不由本类创建。 */
  public AuditEventEntity() {}

  // 以下为只读字段访问器；列名与类型见各自的 @Column / @JdbcTypeCode 声明。
  public UUID getId() {
    return id;
  }

  public String getEntityType() {
    return entityType;
  }

  public UUID getEntityId() {
    return entityId;
  }

  public String getAction() {
    return action;
  }

  public UUID getActorUserId() {
    return actorUserId;
  }

  public String getActorRole() {
    return actorRole;
  }

  public JsonNode getChanges() {
    return changes;
  }

  public String getReason() {
    return reason;
  }

  public JsonNode getEvidence() {
    return evidence;
  }

  public UUID getQuestionId() {
    return questionId;
  }

  public UUID getPaperId() {
    return paperId;
  }

  public OffsetDateTime getCreatedAt() {
    return createdAt;
  }
}
