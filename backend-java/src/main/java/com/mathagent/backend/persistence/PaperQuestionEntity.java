/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/PaperQuestionEntity.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.Table;
import java.time.OffsetDateTime;
import java.util.UUID;
import org.hibernate.annotations.Immutable;

/** paper_questions 的读投影：题目在试卷中的出现位置与原卷题号。只读，不产生 INSERT/UPDATE。 */
@Entity
@Immutable
@Table(name = "paper_questions")
public class PaperQuestionEntity {
  @Id
  @Column(name = "id")
  UUID id;

  @Column(name = "paper_id")
  UUID paperId;

  @Column(name = "question_id")
  UUID questionId;

  @Column(name = "candidate_id")
  UUID candidateId;

  @Column(name = "source_order")
  Integer sourceOrder;

  @Column(name = "question_no")
  String questionNo;

  @Column(name = "created_at")
  OffsetDateTime createdAt;

  /** JPA 需要的无参构造；实例只由查询加载，不由本类创建。 */
  public PaperQuestionEntity() {}

  // 以下为只读字段访问器；列名见各自的 @Column 声明。
  public UUID getId() {
    return id;
  }

  public UUID getPaperId() {
    return paperId;
  }

  public UUID getQuestionId() {
    return questionId;
  }

  public UUID getCandidateId() {
    return candidateId;
  }

  public Integer getSourceOrder() {
    return sourceOrder;
  }

  public String getQuestionNo() {
    return questionNo;
  }

  public OffsetDateTime getCreatedAt() {
    return createdAt;
  }
}
