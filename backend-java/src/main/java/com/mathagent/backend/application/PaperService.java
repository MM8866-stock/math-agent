/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/PaperService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import com.mathagent.backend.api.PaperDto;
import com.mathagent.backend.api.QuestionDto;
import com.mathagent.backend.persistence.PaperFilters;
import com.mathagent.backend.persistence.PaperQueries;
import java.math.BigInteger;
import java.util.List;
import java.util.UUID;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** 试卷读服务：编排列表、详情、题目、处理历史与审计事件五个用例。 */
@Service
public class PaperService {
  private final PaperQueries queries;

  /** 注入试卷查询仓库。 */
  public PaperService(PaperQueries queries) {
    this.queries = queries;
  }

  @JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
  /** 试卷分页响应。 */
  public record PageDto(List<PaperDto> items, long total, BigInteger page, int pageSize) {
    /** 以 long 页码构造的便捷重载。 */
    public PageDto(List<PaperDto> items, long total, long page, int pageSize) {
      this(items, total, BigInteger.valueOf(page), pageSize);
    }
  }

  @Transactional(readOnly = true)
  /** 试卷列表：按过滤条件分页查询，并一次性补齐每份试卷的题数。 */
  public PageDto list(PaperFilters filters) {
    var result = queries.list(filters);
    return new PageDto(
        result.papers().stream()
            .map(p -> PaperDto.from(p, result.questionCounts().getOrDefault(p.getId(), 0L), false))
            .toList(),
        result.total(),
        filters.page(),
        filters.pageSize());
  }

  @Transactional(readOnly = true)
  /** 试卷详情：不存在时抛 PaperNotFound；详情响应附带 source_info。 */
  public PaperDto detail(UUID id) {
    var result = queries.detail(id);
    if (result == null) throw new PaperNotFound();
    return PaperDto.from(result.paper(), result.questionCount(), true);
  }

  /** 试卷题目：与 Python paper_questions 一致，展示题干按该关联的原卷题号清理。 */
  @Transactional(readOnly = true)
  public PaperDto.Questions questions(UUID id) {
    if (!queries.exists(id)) throw new PaperNotFound();
    return new PaperDto.Questions(
        queries.questions(id).stream()
            .map(
                row ->
                    new PaperDto.QuestionItem(
                        row.questionId(),
                        row.questionNumber(),
                        row.sourceOrder(),
                        row.questionNo(),
                        row.questionType(),
                        QuestionDto.displayStem(row.stemText(), row.questionNo()),
                        row.qualityStatus(),
                        row.candidateId(),
                        row.candidateStatus(),
                        row.duplicateOfQuestionId()))
            .toList());
  }

  /** 处理历史：当前结果指针只影响 is_current_result，不改变排序。 */
  @Transactional(readOnly = true)
  public PaperDto.History processingHistory(UUID id) {
    if (!queries.exists(id)) throw new PaperNotFound();
    return new PaperDto.History(
        queries.processingHistory(id).stream()
            .map(
                row ->
                    new PaperDto.HistoryItem(
                        row.id(),
                        row.jobType(),
                        row.status(),
                        row.stage(),
                        row.progress(),
                        row.errorCode(),
                        row.parentJobId(),
                        row.currentResult(),
                        row.startedAt(),
                        row.finishedAt(),
                        row.createdAt()))
            .toList());
  }

  /** 审计事件：与题目侧同一投影形状。 */
  @Transactional(readOnly = true)
  public PaperDto.AuditEvents auditEvents(UUID id) {
    if (!queries.exists(id)) throw new PaperNotFound();
    return new PaperDto.AuditEvents(
        queries.auditEvents(id).stream().map(QuestionDto::auditEvent).toList());
  }

  /** 试卷不存在：由 ApiErrors 映射为 404 RESOURCE_NOT_FOUND。 */
  public static final class PaperNotFound extends RuntimeException {}
}
