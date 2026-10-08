/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ReviewQueryService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.databind.JsonNode;
import com.mathagent.backend.api.ReviewDto;
import com.mathagent.backend.domain.QuestionPresentation;
import com.mathagent.backend.domain.ReviewVisibility;
import com.mathagent.backend.persistence.ImportBatchEntity;
import com.mathagent.backend.persistence.ImportJobEntity;
import com.mathagent.backend.persistence.PaperEntity;
import com.mathagent.backend.persistence.QuestionCandidateEntity;
import com.mathagent.backend.persistence.QuestionEntity;
import com.mathagent.backend.persistence.QuestionQueries;
import com.mathagent.backend.persistence.ReviewQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 审核读取的应用层，对照 Python {@code app/api/reviews.py} 的 {@code list_reviews} 与 {@code review_context}，以及
 * {@code app/services/questions/review.py} 的 {@code candidate_for_mutation} 授权链。
 *
 * <p>上下文入口必须在事务内按“候选 → 锁任务 → 授权 → 锁试卷 → 可见性复核”的顺序取数，因此不能统一标 {@code readOnly}。
 */
@Service
public class ReviewQueryService {
  private final ReviewQueries reviews;
  private final QuestionQueries questions;

  /** 注入审核查询仓库与题目读投影（后者用于正式题投影）。 */
  public ReviewQueryService(ReviewQueries reviews, QuestionQueries questions) {
    this.reviews = reviews;
    this.questions = questions;
  }

  /** 审核列表：路由/试卷/题型过滤，按 created_at,id 升序分页。 */
  @Transactional(readOnly = true)
  public ReviewDto.Page list(
      String route, UUID paperId, String questionType, long page, int pageSize) {
    JwtIdentity.Identity identity = currentIdentity();
    boolean admin = isAdmin(identity);
    Map<String, Object> built =
        reviews.listParams(route, paperId, questionType, identity.userId(), admin);
    String where = (String) built.get("where");
    @SuppressWarnings("unchecked")
    Map<String, Object> params = (Map<String, Object>) built.get("params");
    long total = reviews.count(where, params);
    long offset = (page - 1L) * pageSize;
    if (offset > Integer.MAX_VALUE) return new ReviewDto.Page(List.of(), total, page, pageSize);
    List<ReviewDto.Item> items = new ArrayList<>();
    for (UUID candidateId : reviews.candidateIds(where, params, (int) offset, pageSize)) {
      items.add(item(candidateId));
    }
    return new ReviewDto.Page(items, total, page, pageSize);
  }

  /** 审核上下文：命中可见性过滤时返回完整投影，否则走变更路径授权给出同码错误。 */
  @Transactional
  public ReviewDto.Context context(UUID candidateId) {
    JwtIdentity.Identity identity = currentIdentity();
    ReviewQueries.Row row = reviews.context(candidateId, identity.userId(), isAdmin(identity));
    if (row == null) {
      authorizeCandidate(candidateId, identity);
      // 授权链已通过却仍取不到行，说明候选不属于任何可见任务；与 Python 同码同消息。
      throw new ReviewContextNotFound();
    }
    QuestionCandidateEntity candidate = reviews.candidate(candidateId);
    QuestionEntity question = loadQuestion(row);
    QuestionPresentation.Result presentation = presentation(candidate);
    return new ReviewDto.Context(
        candidate(candidate),
        new ReviewDto.PaperRef(
            row.paperId(), row.paperTitle(), row.standardFileId(), row.sourceUrl()),
        question == null
            ? null
            : new ReviewDto.FormalQuestion(
                question.getId(),
                question.getQuestionNumber() == null ? 0L : question.getQuestionNumber(),
                question.getQuestionType(),
                question.getStemText(),
                question.getOptionsJson(),
                question.getAnswerText(),
                question.getSolutionText(),
                question.getQualityStatus(),
                question.getVersion()),
        new ReviewDto.Source(
            candidate.getPageRange(), candidate.getMarkdownSpan(), candidate.getBlockIds()),
        new ReviewDto.Presentation(
            presentation.markdown(),
            presentation.stemText(),
            presentation.options(),
            presentation.questionType()),
        row.relationId());
  }

  /**
   * 变更路径的授权与可见性复核，对照 Python {@code candidate_for_mutation}。
   *
   * <p>只做校验与加锁，不修改任何行；写操作属后续切片。
   */
  @Transactional
  public void authorizeCandidate(UUID candidateId, JwtIdentity.Identity identity) {
    QuestionCandidateEntity candidate = reviews.candidate(candidateId);
    if (candidate == null) throw new CandidateNotFound();
    ImportJobEntity job = reviews.lockJob(candidate.getImportJobId());
    if (job == null) throw new ImportJobNotFound();
    if (ReviewVisibility.isPrivate(candidate, job)) {
      if (identity == null) throw new ReviewPermissionDenied();
      ImportBatchEntity batch = reviews.batch(job.getBatchId());
      if (!ReviewVisibility.isMineruActor(job, batch, identity.userId(), isAdmin(identity))) {
        throw new ReviewPermissionDenied();
      }
      if (ReviewVisibility.isCancelled(job)) {
        throw new DraftNotPublishable("Import job is no longer reviewable");
      }
    }
    PaperEntity paper = reviews.lockPaper(job.getPaperId());
    if (paper == null) throw new PaperService.PaperNotFound();
    if (ReviewVisibility.isMineruCandidate(candidate.getSplitEvidence())
        && !ReviewVisibility.isActiveCandidate(candidate)) {
      throw new DraftNotPublishable("Candidate belongs to a historical import result");
    }
    if (!reviews.jobVisible(job.getId())) {
      throw new DraftNotPublishable("Candidate belongs to a historical import result");
    }
  }

  /** 正式题投影；批准成功后用它构造响应，对照 Python {@code _question}。 */
  public ReviewDto.FormalQuestion formalQuestion(UUID questionId) {
    QuestionEntity question = questions.find(questionId);
    if (question == null) throw new CandidateReviewService.QuestionNotFound();
    return new ReviewDto.FormalQuestion(
        question.getId(),
        question.getQuestionNumber() == null ? 0L : question.getQuestionNumber(),
        question.getQuestionType(),
        question.getStemText(),
        question.getOptionsJson(),
        question.getAnswerText(),
        question.getSolutionText(),
        question.getQualityStatus(),
        question.getVersion());
  }

  /** 取候选实体行；写路径在锁行之后用它做差量与状态判定。 */
  public QuestionCandidateEntity candidateRow(UUID candidateId) {
    return reviews.candidate(candidateId);
  }

  /** 候选详情投影；写路径在提交前用它构造响应。 */
  public ReviewDto.Candidate candidateDetail(UUID candidateId) {
    // 写路径刚发过原生 UPDATE，这里必须绕开一级缓存读回，否则响应体是改前的状态。
    QuestionCandidateEntity row = reviews.freshCandidate(candidateId);
    if (row == null) throw new CandidateNotFound();
    return candidate(row);
  }

  /** 当前请求身份；SecurityConfig 已保证受保护入口必然存在身份。 */
  private static JwtIdentity.Identity currentIdentity() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id)
      return id;
    return new JwtIdentity.Identity(null, "user");
  }

  private static boolean isAdmin(JwtIdentity.Identity identity) {
    return identity != null && "admin".equals(identity.role());
  }

  /** 列表项：展示题干按原卷题号清理，缺失时给出与 Python 相同的占位文本。 */
  private ReviewDto.Item item(UUID candidateId) {
    QuestionCandidateEntity candidate = reviews.candidate(candidateId);
    ReviewQueries.Row row = reviews.row(candidateId);
    QuestionEntity question = loadQuestion(row);
    QuestionPresentation.Result presentation = presentation(candidate);
    boolean provisional =
        question != null
            && "provisional".equals(question.getQualityStatus())
            && "approved".equals(candidate.getStatus());
    String stem = presentation.stemText();
    if (stem == null || stem.isEmpty()) stem = "题干未能从原文恢复";
    return new ReviewDto.Item(
        candidate.getId(),
        provisional ? "provisional" : "required",
        candidate.getStatus(),
        candidate.getQuestionType(),
        stem,
        candidate.getQuestionNo(),
        row == null ? null : row.paperId(),
        row == null ? null : row.paperTitle(),
        question == null ? null : question.getId(),
        question == null ? null : question.getQualityStatus(),
        question == null ? null : question.getVersion(),
        candidate.getVersion(),
        recognitionReview(candidate.getSplitEvidence()));
  }

  /** 候选详情投影，对照 Python {@code _candidate(detail=True)}。 */
  private static ReviewDto.Candidate candidate(QuestionCandidateEntity row) {
    JsonNode evidence = row.getSplitEvidence();
    return new ReviewDto.Candidate(
        row.getId(),
        row.getStatus(),
        row.getQuestionType(),
        row.getStemText(),
        row.getOptionsJson(),
        row.getAnswerText(),
        row.getSolutionText(),
        row.getFormulas(),
        row.getFigures(),
        row.getContentFingerprint(),
        row.getEmbeddingStatus(),
        row.getVersion(),
        row.getHardGateFailed(),
        row.getDuplicateOfQuestionId(),
        row.getQuestionNo(),
        row.getPageRange(),
        row.getMarkdownSpan(),
        row.getBlockIds(),
        evidence,
        row.getDuplicateEvidence(),
        text(evidence, "bundle_hash"),
        text(evidence, "content_hash"),
        recognitionReview(evidence));
  }

  /** 展示投影：无 markdown 原文时由已存字段恢复。 */
  private static QuestionPresentation.Result presentation(QuestionCandidateEntity row) {
    return QuestionPresentation.present(
        row.getSplitEvidence(),
        row.getStemText(),
        row.getOptionsJson(),
        row.getQuestionType(),
        row.getQuestionNo());
  }

  /** 正式题按 id 读取；行里没有正式题引用时返回 null。 */
  private QuestionEntity loadQuestion(ReviewQueries.Row row) {
    return row == null || row.questionId() == null ? null : questions.find(row.questionId());
  }

  private static JsonNode recognitionReview(JsonNode evidence) {
    return evidence != null && evidence.isObject() ? evidence.get("recognition_review") : null;
  }

  private static String text(JsonNode node, String field) {
    if (node == null || !node.isObject()) return null;
    JsonNode value = node.get(field);
    return value != null && value.isTextual() ? value.asText() : null;
  }

  /** 候选不存在：与 Python {@code candidate_or_404} 的码与消息一致。 */
  public static final class CandidateNotFound extends RuntimeException {}

  /** 候选引用的任务缺失：与 Python {@code authorize_review_candidate} 的码与消息一致。 */
  public static final class ImportJobNotFound extends RuntimeException {}

  /** 无权访问未发布材料。 */
  public static final class ReviewPermissionDenied extends RuntimeException {}

  /** 候选不属于可发布结果；消息由抛出点决定。 */
  public static final class DraftNotPublishable extends RuntimeException {
    private final String message;

    /** 固定错误码、逐字对齐 Python 的消息。 */
    public DraftNotPublishable(String message) {
      super(message);
      this.message = message;
    }

    /** 响应里写出的消息。 */
    public String message() {
      return message;
    }
  }

  /** 可见性通过但上下文行仍缺失时的兜底错误。 */
  public static final class ReviewContextNotFound extends RuntimeException {}
}
