/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/QuestionDto.java）。 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import com.fasterxml.jackson.databind.annotation.JsonSerialize;
import com.mathagent.backend.persistence.AuditEventEntity;
import java.math.BigInteger;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 题目读投影的响应形状，对照 Python {@code serialize_question}、{@code question_papers}、 {@code
 * question_audit_events}：可空字段保留为显式 null，空数组与空对象按原值输出，数组保持原顺序。
 */
public final class QuestionDto {
  private QuestionDto() {}

  /** 原卷题号前缀：与 Python _ORIGINAL_NUMBER_RE 逐字符一致。 */
  private static final Pattern ORIGINAL_NUMBER =
      Pattern.compile("^([ \\t]*)([0-9]{1,3})[ \\t]*[.．、)）](?![ \\t]*[0-9])[ \\t]*");

  /**
   * 展示层题号规范化：仅当题干开头的题号与独立原卷题号一致时移除。
   *
   * <p>只作用于响应；数据库 stem_text 原文不写回。对照 Python {@code strip_original_question_no}。
   */
  public static String displayStem(String stemText, String questionNo) {
    if (stemText == null) return null;
    if (questionNo == null || !questionNo.matches("[0-9]{1,3}")) return stemText;
    Matcher match = ORIGINAL_NUMBER.matcher(stemText);
    if (!match.find() || !match.group(2).equals(questionNo)) return stemText;
    String rest = stemText.substring(match.end());
    if (rest.strip().isEmpty()) return stemText;
    return match.group(1) + rest;
  }

  /** 审计事件响应形状；题目与试卷两个入口共用。 */
  public static AuditEventItem auditEvent(AuditEventEntity event) {
    return new AuditEventItem(
        event.getId(),
        event.getAction(),
        event.getActorUserId(),
        event.getActorRole(),
        event.getChanges(),
        event.getReason(),
        event.getEvidence(),
        event.getCreatedAt());
  }

  /** 题目分页响应。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Page(List<Item> items, long total, BigInteger page, int pageSize) {}

  /** 列表摘要：不含 options_json/figures 等详情字段。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Item(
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
      @JsonSerialize(using = PaperDto.PythonTimestamp.class) OffsetDateTime updatedAt) {}

  /** 题目详情：在摘要字段之外附带选项、答案、题图等完整内容。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Detail(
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
      JsonNode optionsJson,
      String answerText,
      String solutionText,
      JsonNode formulas,
      List<Map<String, Object>> figures,
      String contentFingerprint,
      JsonNode knowledgePoints) {}

  /** 题目所在试卷响应。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Papers(List<PaperItem> items) {}

  /** 题目关联的试卷条目。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record PaperItem(
      UUID paperId,
      String paperTitle,
      int sourceOrder,
      String questionNo,
      String sourceCitation,
      Integer examYear,
      String region,
      String examType) {}

  /** 题目审计事件响应。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record AuditEvents(List<AuditEventItem> items) {}

  /** 单条审计事件响应条目，题目与试卷两个入口共用。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record AuditEventItem(
      UUID id,
      String action,
      UUID actorUserId,
      String actorRole,
      JsonNode changes,
      String reason,
      JsonNode evidence,
      @JsonSerialize(using = PaperDto.PythonTimestamp.class) OffsetDateTime createdAt) {}

  /** 重复候选响应：候选摘要加所属试卷。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Duplicates(List<DuplicateItem> items) {}

  /** 单条重复候选，对照 Python {@code duplicate_candidates} 的字段与顺序。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record DuplicateItem(
      UUID id,
      UUID paperId,
      String paperTitle,
      String questionNo,
      String questionType,
      String stemText,
      String status,
      Double duplicateSimilarity,
      JsonNode duplicateEvidence,
      @JsonSerialize(using = PaperDto.PythonTimestamp.class) OffsetDateTime createdAt) {}
}
