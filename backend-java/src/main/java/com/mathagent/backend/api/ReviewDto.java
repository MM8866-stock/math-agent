/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ReviewDto.java）。 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import com.fasterxml.jackson.databind.annotation.JsonSerialize;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * 审核读取的响应结构，对照 Python {@code app/api/reviews.py} 的 {@code _review_item} / {@code _candidate} /
 * {@code review_context}。
 */
public final class ReviewDto {
  private ReviewDto() {}

  /** 审核列表分页。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Page(List<Item> items, long total, long page, int pageSize) {}

  /** 列表项：路由、候选状态与展示题干。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Item(
      UUID id,
      String reviewRoute,
      String status,
      String questionType,
      String stemText,
      String questionNo,
      UUID paperId,
      String paperTitle,
      UUID questionId,
      String qualityStatus,
      Integer questionVersion,
      Integer version,
      JsonNode recognitionReview) {}

  /** 审核上下文：候选、试卷、正式题、来源与展示字段。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Context(
      Candidate candidate,
      PaperRef paper,
      FormalQuestion formalQuestion,
      Source source,
      Presentation presentation,
      UUID relationId) {}

  /** 候选详情投影，对照 Python {@code _candidate(detail=True)}。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Candidate(
      UUID id,
      String status,
      String questionType,
      String stemText,
      JsonNode optionsJson,
      String answerText,
      String solutionText,
      JsonNode formulas,
      JsonNode figures,
      String contentFingerprint,
      String embeddingStatus,
      Integer version,
      Boolean hardGateFailed,
      UUID duplicateOfQuestionId,
      String questionNo,
      JsonNode pageRange,
      JsonNode markdownSpan,
      JsonNode blockIds,
      JsonNode splitEvidence,
      JsonNode duplicateEvidence,
      String bundleHash,
      String contentHash,
      JsonNode recognitionReview) {}

  /** 上下文里的试卷引用。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record PaperRef(UUID id, String paperTitle, UUID standardFileId, String sourceUrl) {}

  /** 上下文里的正式题投影，对照 Python {@code _question}。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record FormalQuestion(
      UUID id,
      long questionNumber,
      String questionType,
      String stemText,
      JsonNode optionsJson,
      String answerText,
      String solutionText,
      String qualityStatus,
      Integer version) {}

  /** 切题来源证据的三个可选字段。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Source(JsonNode pageRange, JsonNode markdownSpan, JsonNode blockIds) {}

  /** 展示投影，对照 Python {@code present_review_content} 的输出。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Presentation(
      String markdown, String stemText, List<String> options, String questionType) {}

  /** 相似题结果：摘要字段 + 相似度、结构匹配与差异。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Similar(List<SimilarItem> items, String embeddingVersion) {}

  /** 相似题单项，字段与题目摘要一致并追加三个比较字段。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record SimilarItem(
      UUID id,
      long questionNumber,
      String questionType,
      String stemText,
      String qualityStatus,
      String subject,
      String stage,
      String grade,
      Integer difficultyScore,
      String difficultyLabel,
      long paperCount,
      Integer version,
      @JsonSerialize(using = PaperDto.PythonTimestamp.class) OffsetDateTime createdAt,
      @JsonSerialize(using = PaperDto.PythonTimestamp.class) OffsetDateTime updatedAt,
      double similarity,
      boolean structuralMatch,
      Map<String, Object> differences) {}
}
