/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/QuestionEntity.java）。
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
 * questions 表的读投影。Alembic 拥有表结构；本类不产生 INSERT/UPDATE，也不映射可写列。
 *
 * <p>JSONB 列用 {@link JsonNode} 走真实 jsonb 读写路径（不是字符串拼接）；PG enum 列映射为字符串，绝不使用 ordinal； 生成列 {@code
 * stem_tsv} 与 Identity 编号 {@code question_number} 只读，任何写入语句都不覆盖它们。
 */
@Entity
@Immutable
@Table(name = "questions")
public class QuestionEntity {
  @Id
  @Column(name = "id")
  UUID id;

  /** Identity 生成列：只读，插入时由数据库分配。 */
  @Column(name = "question_number")
  Long questionNumber;

  /** PG enum question_type_enum 的字符串映射。 */
  @Column(name = "question_type")
  String questionType;

  @Column(name = "stem_text")
  String stemText;

  // JSONB 列：用 JsonNode 走真实 jsonb 读写路径，不做字符串拼接。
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

  // 题内题图镜像，用于读取期补 role；与引用不一致时保持未分类。
  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "figures")
  JsonNode figures;

  @Column(name = "content_fingerprint")
  String contentFingerprint;

  @Column(name = "subject")
  String subject;

  @Column(name = "stage")
  String stage;

  @Column(name = "grade")
  String grade;

  @JdbcTypeCode(SqlTypes.JSON)
  @Column(name = "knowledge_points")
  JsonNode knowledgePoints;

  // 难度分与难度标签都可空，响应中按原值输出。
  @Column(name = "difficulty_score")
  Integer difficultyScore;

  @Column(name = "difficulty_label")
  String difficultyLabel;

  /** PG enum question_quality_status_enum 的字符串映射。 */
  @Column(name = "quality_status")
  String qualityStatus;

  // 乐观并发版本号，读路径只展示不修改。
  @Column(name = "version")
  Integer version;

  @Column(name = "created_at")
  OffsetDateTime createdAt;

  @Column(name = "updated_at")
  OffsetDateTime updatedAt;

  /** JPA 需要的无参构造；实例只由查询加载，不由本类创建。 */
  public QuestionEntity() {}

  // 以下为只读字段访问器；列名与类型见各自的 @Column / @JdbcTypeCode 声明。
  public UUID getId() {
    return id;
  }

  public Long getQuestionNumber() {
    return questionNumber;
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

  public String getSubject() {
    return subject;
  }

  public String getStage() {
    return stage;
  }

  public String getGrade() {
    return grade;
  }

  public JsonNode getKnowledgePoints() {
    return knowledgePoints;
  }

  public Integer getDifficultyScore() {
    return difficultyScore;
  }

  public String getDifficultyLabel() {
    return difficultyLabel;
  }

  public String getQualityStatus() {
    return qualityStatus;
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
