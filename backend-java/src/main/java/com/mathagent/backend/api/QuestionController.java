/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/QuestionController.java）。
 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.QuestionDeletionService;
import com.mathagent.backend.application.QuestionEditService;
import com.mathagent.backend.application.QuestionQueryService;
import com.mathagent.backend.persistence.QuestionQueries;
import jakarta.servlet.http.HttpServletRequest;
import java.math.BigInteger;
import java.util.List;
import java.util.Map;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PatchMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * 共享题库的只读入口，对照 Python {@code app/api/questions.py} 的列表/详情/试卷关联/审计四个 GET。
 *
 * <p>这些是共享只读入口：任何已认证身份（普通 user 或 admin）看到同一份投影，不做本人过滤。
 */
@RestController
@RequestMapping("/api/v1")
public class QuestionController {
  /** PG enum question_type_enum 的取值清单；非法值按 FastAPI 的 422 语义拒绝。 */
  private static final List<String> QUESTION_TYPES =
      List.of("choice", "fill_blank", "subjective", "proof", "unknown");

  /** PG enum question_quality_status_enum 的取值清单。 */
  private static final List<String> QUALITY_STATUSES = List.of("active", "provisional");

  private final QuestionQueryService questions;
  private final QuestionEditService questionEdits;
  private final QuestionDeletionService questionDeletions;

  /** 注入题目查询、编辑与删除服务。 */
  public QuestionController(
      QuestionQueryService questions,
      QuestionEditService questionEdits,
      QuestionDeletionService questionDeletions) {
    this.questions = questions;
    this.questionEdits = questionEdits;
    this.questionDeletions = questionDeletions;
  }

  /**
   * 管理员删除正式题：解除全部试卷引用后删本体，返回被解除的试卷数量与 id 列表。
   *
   * <p>此操作不可撤销；共享题会被同时从引用它的每份试卷中移除。
   */
  @DeleteMapping("/questions/{question_id}")
  public Map<String, Object> delete(@PathVariable("question_id") String questionId) {
    return questionDeletions.delete(UuidParameter.parse(questionId, "question_id"));
  }

  /**
   * 按乐观锁更新正式题：先锁向量用途控制，再锁题目行并校验 version。
   *
   * <p>响应是更新后的题目详情；内容字段变化时旧向量行已在同一事务内删除，重算任务属阶段 3。
   */
  @PatchMapping("/questions/{question_id}")
  public QuestionDto.Detail patch(
      @PathVariable("question_id") String questionId, @RequestBody Map<String, Object> body) {
    return questionEdits.update(UuidParameter.parse(questionId, "question_id"), body).value();
  }

  /** 题目列表：解析分页、关键词与枚举筛选参数后交给服务层。 */
  @GetMapping("/questions")
  public QuestionDto.Page list(HttpServletRequest request) {
    BigInteger page = QueryParameters.page(QueryParameters.last(request, "page"));
    int size =
        QueryParameters.size("page_size", QueryParameters.last(request, "page_size"), 20, 100);
    String examYear = QueryParameters.last(request, "exam_year");
    Integer year = examYear == null ? null : QueryParameters.integer("exam_year", examYear);
    return questions.list(
        new QuestionQueries.Filters(
            QueryParameters.last(request, "q"),
            QueryParameters.last(request, "subject"),
            enumValue(
                "question_type", QueryParameters.last(request, "question_type"), QUESTION_TYPES),
            QueryParameters.last(request, "grade"),
            year,
            QueryParameters.last(request, "region"),
            QueryParameters.last(request, "exam_type"),
            enumValue(
                "quality_status",
                QueryParameters.last(request, "quality_status"),
                QUALITY_STATUSES),
            page,
            size));
  }

  /** 题目重复候选：被判为重复于该题的候选题列表。 */
  @GetMapping("/questions/{question_id}/duplicate-candidates")
  public QuestionDto.Duplicates duplicateCandidates(
      @PathVariable("question_id") String questionId) {
    return questions.duplicateCandidates(UuidParameter.parse(questionId, "question_id"));
  }

  /** 相似题：限定生效向量版本，按距离与 id 排序。 */
  @GetMapping("/questions/{question_id}/similar")
  public ReviewDto.Similar similar(
      HttpServletRequest request, @PathVariable("question_id") String questionId) {
    int limit = QueryParameters.size("limit", QueryParameters.last(request, "limit"), 10, 50);
    return questions.similar(UuidParameter.parse(questionId, "question_id"), limit);
  }

  /** 题目详情：不存在时抛 QuestionNotFound，由 ApiErrors 映射为 404。 */
  @GetMapping("/questions/{question_id}")
  public QuestionDto.Detail detail(@PathVariable("question_id") String questionId) {
    return questions.detail(UuidParameter.parse(questionId, "question_id"));
  }

  /** 题目所在试卷：exam_year 倒序且 NULL 最后。 */
  @GetMapping("/questions/{question_id}/papers")
  public QuestionDto.Papers papers(@PathVariable("question_id") String questionId) {
    return questions.papers(UuidParameter.parse(questionId, "question_id"));
  }

  /** 题目审计事件：按时间倒序返回，同一时间按 id 倒序。 */
  @GetMapping("/questions/{question_id}/audit-events")
  public QuestionDto.AuditEvents auditEvents(@PathVariable("question_id") String questionId) {
    return questions.auditEvents(UuidParameter.parse(questionId, "question_id"));
  }

  /** 与 Pydantic 枚举校验一致的 422：允许值清单同时进入 msg 与 ctx.expected。 */
  private static String enumValue(String name, String value, List<String> allowed) {
    return QueryParameters.enumValue(name, value, allowed);
  }
}
