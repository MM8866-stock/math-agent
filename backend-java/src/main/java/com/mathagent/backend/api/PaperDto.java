/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/PaperDto.java）。 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.core.JsonGenerator;
import com.fasterxml.jackson.databind.JsonSerializer;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.SerializerProvider;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import com.fasterxml.jackson.databind.annotation.JsonSerialize;
import com.mathagent.backend.persistence.PaperEntity;
import java.io.IOException;
import java.time.OffsetDateTime;
import java.time.format.DateTimeFormatter;
import java.util.List;
import java.util.Locale;
import java.util.UUID;

/** serialize_paper 字段对照：列表无 source_info；详情含完整可空 source_info。 */
@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record PaperDto(
    UUID id,
    String paperTitle,
    String sourceProvider,
    String subject,
    String stage,
    String grade,
    String semester,
    Short examYear,
    String region,
    String examType,
    String sourceCitation,
    long questionCount,
    UUID currentResultJobId,
    Integer version,
    @JsonSerialize(using = PythonTimestamp.class) OffsetDateTime createdAt,
    @JsonSerialize(using = PythonTimestamp.class) OffsetDateTime updatedAt,
    @JsonInclude(JsonInclude.Include.NON_NULL) SourceInfo sourceInfo) {

  /** Python datetime.isoformat(): explicit UTC offset and six digits for nonzero micros. */
  public static final class PythonTimestamp extends JsonSerializer<OffsetDateTime> {
    @Override
    public void serialize(OffsetDateTime value, JsonGenerator output, SerializerProvider provider)
        throws IOException {
      String text = value.format(DateTimeFormatter.ofPattern("uuuu-MM-dd'T'HH:mm:ss"));
      if (value.getNano() != 0) text += String.format(Locale.ROOT, ".%06d", value.getNano() / 1000);
      output.writeString(text + value.format(DateTimeFormatter.ofPattern("xxx")));
    }
  }

  /** 试卷来源信息，仅详情响应携带；列表响应不含该字段。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record SourceInfo(
      String sourceExternalId,
      String sourceTitle,
      String originalFilename,
      String sourceUrl,
      String canonicalUrl,
      UUID standardFileId,
      String contentHash) {}

  /** 试卷题目响应。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record Questions(List<QuestionItem> items) {}

  /** 试卷题目投影，对照 Python paper_questions：展示题干已按原卷题号清理。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record QuestionItem(
      UUID questionId,
      long questionNumber,
      int sourceOrder,
      String questionNo,
      String questionType,
      String stemText,
      String qualityStatus,
      UUID candidateId,
      String candidateStatus,
      UUID duplicateOfQuestionId) {}

  /** 处理历史响应。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record History(List<HistoryItem> items) {}

  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  /** 处理历史条目：含阶段、进度与是否为当前结果。 */
  public record HistoryItem(
      UUID id,
      String jobType,
      String status,
      String stage,
      double progress,
      String errorCode,
      UUID parentJobId,
      boolean isCurrentResult,
      @JsonSerialize(using = PythonTimestamp.class) OffsetDateTime startedAt,
      @JsonSerialize(using = PythonTimestamp.class) OffsetDateTime finishedAt,
      @JsonSerialize(using = PythonTimestamp.class) OffsetDateTime createdAt) {}

  /** 试卷审计事件响应：复用题目侧的审计事件条目形状。 */
  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  public record AuditEvents(List<QuestionDto.AuditEventItem> items) {}

  /** 由试卷实体与题数构造 DTO；detail 为 true 时才附带完整 source_info。 */
  public static PaperDto from(PaperEntity p, long questionCount, boolean detail) {
    StringBuilder citation = new StringBuilder();
    if (p.getExamYear() != null) citation.append(p.getExamYear()).append("年");
    if (p.getRegion() != null && !p.getRegion().isEmpty()) citation.append(p.getRegion());
    if (p.getExamType() != null && !p.getExamType().isEmpty()) citation.append(p.getExamType());
    SourceInfo info =
        detail
            ? new SourceInfo(
                p.getSourceExternalId(),
                p.getSourceTitle(),
                p.getOriginalFilename(),
                p.getSourceUrl(),
                p.getCanonicalUrl(),
                p.getStandardFileId(),
                p.getContentHash())
            : null;
    return new PaperDto(
        p.getId(),
        p.getPaperTitle(),
        p.getSourceProvider(),
        p.getSubject(),
        p.getStage(),
        p.getGrade(),
        p.getSemester(),
        p.getExamYear(),
        p.getRegion(),
        p.getExamType(),
        citation.isEmpty() ? null : citation.toString(),
        questionCount,
        p.getCurrentResultJobId(),
        p.getVersion(),
        p.getCreatedAt(),
        p.getUpdatedAt(),
        info);
  }
}
