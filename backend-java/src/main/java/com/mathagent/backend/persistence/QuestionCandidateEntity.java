/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/QuestionCandidateEntity.java）。
 */
package com.mathagent.backend.persistence;

import com.fasterxml.jackson.databind.JsonNode;
import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.Table;
import java.math.BigDecimal;
import java.time.OffsetDateTime;
import java.util.UUID;
import org.hibernate.annotations.Immutable;
import org.hibernate.annotations.JdbcTypeCode;
import org.hibernate.type.SqlTypes;

/**
 * question_candidates 的读投影，覆盖 Python {@code _candidate(detail=True)} 需要的列。
 *
 * <p>只读：审核读取入口不修改候选，写入属 S2-04 之后的切片。JSONB 列走 {@link JsonNode} 真实 jsonb 路径，PG enum 映射为字符串。
 */
@Entity
@Immutable
@Table(name = "question_candidates")
public class QuestionCandidateEntity {
  @Id
  @Column(name = "id")
  UUID id;

  @Column(name = "import_job_id")
  UUID importJobId;

  @Column(name = "source_order")
  Integer sourceOrder;

  @Column(name = "question_no")
  String questionNo;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "page_range")
  JsonNode pageRange;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "markdown_span")
  JsonNode markdownSpan;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "block_ids")
  JsonNode blockIds;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "split_evidence")
  JsonNode splitEvidence;

  /** PG enum question_type_enum 的字符串映射。 */
  @Column(name = "question_type")
  String questionType;

  @Column(name = "stem_text")
  String stemText;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "options_json")
  JsonNode optionsJson;

  @Column(name = "answer_text")
  String answerText;

  @Column(name = "solution_text")
  String solutionText;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "formulas")
  JsonNode formulas;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "figures")
  JsonNode figures;

  @Column(name = "content_fingerprint")
  String contentFingerprint;

  @Column(name = "embedding_status")
  String embeddingStatus;

  /** PG enum question_candidate_status_enum 的字符串映射。 */
  @Column(name = "status")
  String status;

  @Column(name = "duplicate_of_question_id")
  UUID duplicateOfQuestionId;

  @Column(name = "duplicate_similarity")
  BigDecimal duplicateSimilarity;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "duplicate_evidence")
  JsonNode duplicateEvidence;

  @Column(name = "hard_gate_failed")
  Boolean hardGateFailed;

  @Column(name = "version")
  Integer version;

  @Column(name = "created_at")
  OffsetDateTime createdAt;

  @Column(name = "updated_at")
  OffsetDateTime updatedAt;

  /** JPA 需要的无参构造；实例只由查询加载。 */
  public QuestionCandidateEntity() {}

  public UUID getId() {
    return id;
  }

  public UUID getImportJobId() {
    return importJobId;
  }

  public Integer getSourceOrder() {
    return sourceOrder;
  }

  public String getQuestionNo() {
    return questionNo;
  }

  public JsonNode getPageRange() {
    return pageRange;
  }

  public JsonNode getMarkdownSpan() {
    return markdownSpan;
  }

  public JsonNode getBlockIds() {
    return blockIds;
  }

  public JsonNode getSplitEvidence() {
    return splitEvidence;
  }

  public String getQuestionType() {
    return questionType;
  }

  public String getStemText() {
    return stemText;
  }

  public JsonNode getOptionsJson() {
    return optionsJson;
  }

  public String getAnswerText() {
    return answerText;
  }

  public String getSolutionText() {
    return solutionText;
  }

  public JsonNode getFormulas() {
    return formulas;
  }

  public JsonNode getFigures() {
    return figures;
  }

  public String getContentFingerprint() {
    return contentFingerprint;
  }

  public String getEmbeddingStatus() {
    return embeddingStatus;
  }

  public String getStatus() {
    return status;
  }

  public UUID getDuplicateOfQuestionId() {
    return duplicateOfQuestionId;
  }

  public BigDecimal getDuplicateSimilarity() {
    return duplicateSimilarity;
  }

  public JsonNode getDuplicateEvidence() {
    return duplicateEvidence;
  }

  public Boolean getHardGateFailed() {
    return hardGateFailed;
  }

  public Integer getVersion() {
    return version;
  }

  public OffsetDateTime getCreatedAt() {
    return createdAt;
  }

  public OffsetDateTime getUpdatedAt() {
    return updatedAt;
  }
}
