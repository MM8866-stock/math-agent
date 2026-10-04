/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ReviewController.java）。 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.BatchReviewService;
import com.mathagent.backend.application.CandidateReviewService;
import com.mathagent.backend.application.ReviewQueryService;
import jakarta.servlet.http.HttpServletRequest;
import java.math.BigInteger;
import java.util.List;
import java.util.Map;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PatchMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * 审核读取入口，对照 Python {@code app/api/reviews.py} 的 {@code GET /reviews} 与 {@code GET
 * /question-candidates/{id}/review-context}。
 *
 * <p>可见性由查询层按身份收窄：历史审核队列仍共享，新版未发布结果只给创建者或管理员。
 */
@RestController
@RequestMapping("/api/v1")
public class ReviewController {
  /** PG enum question_type_enum 的取值清单；非法值按 FastAPI 的 422 语义拒绝。 */
  private static final List<String> QUESTION_TYPES =
      List.of("choice", "fill_blank", "subjective", "proof", "unknown");

  private final ReviewQueryService reviews;

  /** 注入审核查询服务。 */
  private final CandidateReviewService candidateReview;

  private final BatchReviewService batchReview;

  /** 注入审核读服务、候选写服务与批量审核服务。 */
  public ReviewController(
      ReviewQueryService reviews,
      CandidateReviewService candidateReview,
      BatchReviewService batchReview) {
    this.reviews = reviews;
    this.candidateReview = candidateReview;
    this.batchReview = batchReview;
  }

  /** 批量审核：全批原子地通过、拒绝或删除，任一条失败整批回滚。 */
  @PostMapping("/reviews/batch")
  public Map<String, Object> batchReviews(@RequestBody Map<String, Object> body) {
    return batchReview.batch(body);
  }

  /** 审核列表：route/paper_id/question_type 过滤与分页。 */
  @GetMapping("/reviews")
  public ReviewDto.Page list(HttpServletRequest request) {
    BigInteger page = QueryParameters.page(QueryParameters.last(request, "page"));
    int size =
        QueryParameters.size("page_size", QueryParameters.last(request, "page_size"), 20, 100);
    String paperId = QueryParameters.last(request, "paper_id");
    return reviews.list(
        QueryParameters.last(request, "route"),
        paperId == null ? null : UuidParameter.parse(paperId, "paper_id"),
        QueryParameters.enumValue(
            "question_type", QueryParameters.last(request, "question_type"), QUESTION_TYPES),
        page.longValueExact(),
        size);
  }

  /** 审核上下文：不可见或不可发布时按 Python 的码与消息拒绝。 */
  /** 候选题编辑：按乐观锁更新内容并记录审核审计。 */
  @PatchMapping("/question-candidates/{candidate_id}")
  public ReviewDto.Candidate patchCandidate(
      @PathVariable("candidate_id") String candidateId, @RequestBody Map<String, Object> body) {
    return candidateReview.update(UuidParameter.parse(candidateId, "candidate_id"), body);
  }

  /** 候选题批准：发布为正式题并建立试卷关联。 */
  @PostMapping("/question-candidates/{candidate_id}/approve")
  public ReviewDto.FormalQuestion approveCandidate(
      @PathVariable("candidate_id") String candidateId, @RequestBody Map<String, Object> body) {
    return candidateReview.approve(UuidParameter.parse(candidateId, "candidate_id"), body);
  }

  /** 候选题驳回：记录理由并把候选置为 rejected。 */
  @PostMapping("/question-candidates/{candidate_id}/reject")
  public ReviewDto.Candidate rejectCandidate(
      @PathVariable("candidate_id") String candidateId, @RequestBody Map<String, Object> body) {
    return candidateReview.reject(UuidParameter.parse(candidateId, "candidate_id"), body);
  }

  /** 重复关联：把候选判为与指定正式题重复。 */
  @PostMapping("/question-candidates/{candidate_id}/link-duplicate")
  public ReviewDto.Candidate linkDuplicate(
      @PathVariable("candidate_id") String candidateId, @RequestBody Map<String, Object> body) {
    return candidateReview.linkDuplicate(UuidParameter.parse(candidateId, "candidate_id"), body);
  }

  @GetMapping("/question-candidates/{candidate_id}/review-context")
  public ReviewDto.Context context(@PathVariable("candidate_id") String candidateId) {
    return reviews.context(UuidParameter.parse(candidateId, "candidate_id"));
  }
}
