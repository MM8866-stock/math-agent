/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/PaperEntity.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.Table;
import java.time.OffsetDateTime;
import java.util.UUID;
import org.hibernate.annotations.Immutable;

/** 只映射查询投影所需列；Alembic 拥有表结构，不把实体作为 HTTP 响应。 */
@Entity
@Immutable
@Table(name = "papers")
public class PaperEntity {
  @Id
  @Column(name = "id")
  UUID id;

  @Column(name = "paper_title")
  String paperTitle;

  @Column(name = "source_provider")
  String sourceProvider;

  @Column(name = "source_external_id")
  String sourceExternalId;

  @Column(name = "source_url")
  String sourceUrl;

  @Column(name = "canonical_url")
  String canonicalUrl;

  @Column(name = "source_title")
  String sourceTitle;

  @Column(name = "original_filename")
  String originalFilename;

  // 关联的标准文件 ID；未关联时为 NULL。
  @Column(name = "standard_file_id")
  UUID standardFileId;

  // 原始文件内容哈希，用于去重判定。
  @Column(name = "content_hash")
  String contentHash;

  @Column(name = "subject")
  String subject;

  @Column(name = "stage")
  String stage;

  @Column(name = "grade")
  String grade;

  @Column(name = "semester")
  String semester;

  // 考试年份可空，响应中保留为显式 null。
  @Column(name = "exam_year")
  Short examYear;

  @Column(name = "region")
  String region;

  @Column(name = "exam_type")
  String examType;

  // 当前结果指针；为 NULL 的试卷不出现在列表，只在详情中可见。
  @Column(name = "current_result_job_id")
  UUID currentResultJobId;

  // 乐观并发版本号，读路径只展示不修改。
  @Column(name = "version")
  Integer version;

  @Column(name = "created_at")
  OffsetDateTime createdAt;

  @Column(name = "updated_at")
  OffsetDateTime updatedAt;

  /** JPA 需要的无参构造；实例只由查询加载，不由本类创建。 */
  public PaperEntity() {}

  // 以下为只读字段访问器；列名与可空性见各自的 @Column 声明。
  public UUID getId() {
    return id;
  }

  public String getPaperTitle() {
    return paperTitle;
  }

  public String getSourceProvider() {
    return sourceProvider;
  }

  public String getSourceExternalId() {
    return sourceExternalId;
  }

  public String getSourceUrl() {
    return sourceUrl;
  }

  public String getCanonicalUrl() {
    return canonicalUrl;
  }

  public String getSourceTitle() {
    return sourceTitle;
  }

  public String getOriginalFilename() {
    return originalFilename;
  }

  public UUID getStandardFileId() {
    return standardFileId;
  }

  public String getContentHash() {
    return contentHash;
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

  public String getSemester() {
    return semester;
  }

  public Short getExamYear() {
    return examYear;
  }

  public String getRegion() {
    return region;
  }

  public String getExamType() {
    return examType;
  }

  public UUID getCurrentResultJobId() {
    return currentResultJobId;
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
