/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/CandidateReviewService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.api.ReviewDto;
import com.mathagent.backend.domain.ContentFingerprint;
import com.mathagent.backend.domain.QuestionFigures;
import com.mathagent.backend.domain.ReviewVisibility;
import com.mathagent.backend.persistence.CandidateReviewQueries;
import com.mathagent.backend.persistence.QuestionCandidateEntity;
import com.mathagent.backend.security.JwtIdentity;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 候选题写路径的事务编排，对照 Python {@code app/api/reviews.py} 的三个写入口与 {@code
 * app/services/questions/review.py}。
 *
 * <p>顺序照搬 Python：先走 {@code candidate_for_mutation}（锁任务 → 鉴权/取消/历史结果 → 锁试卷 → 结果可见性 → 锁候选行），再校验
 * version，最后差量更新或改状态并写审核审计。
 *
 * <p>本类当前覆盖 legacy 路径（编辑、驳回、重复关联）；MinerU 路径需要 bundle/content hash 与人工证据校验， 尚未实现，调用时会按 Python 的
 * {@code DRAFT_NOT_PUBLISHABLE} 拒绝，而不是静默按 legacy 处理。
 */
@Service
public class CandidateReviewService {
  /** 参与向量内容判定的字段，与 Python {@code update_candidate} 一致。 */
  private static final Set<String> VECTOR_FIELDS =
      Set.of("question_type", "stem_text", "options_json", "formulas");

  /** PG enum question_type_enum 的取值清单。 */
  private static final List<String> QUESTION_TYPES =
      List.of("choice", "fill_blank", "subjective", "proof", "unknown");

  private static final ObjectMapper JSON = new ObjectMapper();

  private final CandidateReviewQueries edits;
  private final ReviewQueryService reviews;

  /** 注入候选写路径与审核读服务（后者提供鉴权与响应投影）。 */
  public CandidateReviewService(CandidateReviewQueries edits, ReviewQueryService reviews) {
    this.edits = edits;
    this.reviews = reviews;
  }

  /** PATCH：按乐观锁更新候选题内容并记录审核审计。 */
  @Transactional
  public ReviewDto.Candidate update(UUID candidateId, Map<String, Object> body) {
    JwtIdentity.Identity identity = identity();
    QuestionCandidateEntity candidate = mutation(candidateId, identity);
    int version = requiredVersion(body);
    if (candidate.getVersion() == null || candidate.getVersion() != version) {
      throw new CandidateVersionConflict();
    }
    rejectUnknownFields(body);
    // MinerU 候选的编辑要按 source_review 的规则撤销内容批准，本切片未实现，按 Python 拒绝而不是降级。
    if (ReviewVisibility.isMineruRegionCandidate(candidate.getSplitEvidence())) {
      throw new ReviewQueryService.DraftNotPublishable(
          "MinerU region candidate editing is not implemented in this slice");
    }

    Map<String, Object> values = new LinkedHashMap<>();
    Map<String, Object> changes = new LinkedHashMap<>();
    for (String field : CandidateReviewQueries.EDITABLE) {
      if (!body.containsKey(field)) continue;
      Object incoming = incoming(field, body.get(field), candidate);
      Object current = current(candidate, field);
      if (!Objects.equals(current, incoming)) {
        Map<String, Object> change = new LinkedHashMap<>();
        change.put("old", current);
        change.put("new", incoming);
        changes.put(field, change);
        values.put(field, incoming);
      }
    }
    String effectiveType =
        values.containsKey("question_type")
            ? (String) values.get("question_type")
            : candidate.getQuestionType();
    Object effectiveOptions =
        values.containsKey("options_json")
            ? values.get("options_json")
            : candidate.getOptionsJson();
    if ("choice".equals(effectiveType) && !truthy(effectiveOptions)) {
      throw new QuestionEditService.BusinessValidation("Choice questions require options");
    }
    boolean vectorContentChanged = !disjoint(changes.keySet(), VECTOR_FIELDS);
    if (vectorContentChanged) {
      values.put(
          "content_fingerprint",
          ContentFingerprint.of(
              effectiveType,
              (String) effectiveValue(values, candidate, "stem_text"),
              (JsonNode) effectiveValue(values, candidate, "options_json"),
              (JsonNode) effectiveValue(values, candidate, "formulas")));
      values.put("embedding_status", "stale");
      edits.deleteEmbeddings(candidateId);
    }
    edits.applyUpdate(candidateId, values);
    edits.appendAudit(
        candidateId,
        candidate.getImportJobId(),
        identity.userId(),
        identity.role(),
        "review.edited",
        changes.isEmpty() ? null : AuditChangesBridge.encode(changes),
        null,
        null,
        null,
        null);
    edits.clear();
    return reviews.candidateDetail(candidateId);
  }

  /** POST reject：拒绝候选并记录理由。 */
  @Transactional
  public ReviewDto.Candidate reject(UUID candidateId, Map<String, Object> body) {
    JwtIdentity.Identity identity = identity();
    QuestionCandidateEntity candidate = mutation(candidateId, identity);
    int version = requiredVersion(body);
    if (candidate.getVersion() == null || candidate.getVersion() != version) {
      throw new CandidateVersionConflict();
    }
    String reason = body.get("reason") instanceof String text ? text : "";
    rejectLocked(candidate, identity, reason);
    return reviews.candidateDetail(candidateId);
  }

  /** 已锁候选的驳回执行体，单条与批量共用。 */
  public void rejectLocked(
      QuestionCandidateEntity candidate, JwtIdentity.Identity identity, String reason) {
    UUID candidateId = candidate.getId();
    if (ReviewVisibility.isMineruRegionCandidate(candidate.getSplitEvidence())) {
      throw new ReviewQueryService.DraftNotPublishable(
          "MinerU region candidate rejection is not implemented in this slice");
    }
    edits.markReviewed(candidateId, "rejected", identity.userId(), null);
    edits.appendAudit(
        candidateId,
        candidate.getImportJobId(),
        identity.userId(),
        identity.role(),
        "review.rejected",
        null,
        null,
        reason,
        null,
        null);
  }

  /** POST link-duplicate：把候选判为与指定正式题重复。 */
  @Transactional
  public ReviewDto.Candidate linkDuplicate(UUID candidateId, Map<String, Object> body) {
    JwtIdentity.Identity identity = identity();
    QuestionCandidateEntity candidate = mutation(candidateId, identity);
    int version = requiredVersion(body);
    if (candidate.getVersion() == null || candidate.getVersion() != version) {
      throw new CandidateVersionConflict();
    }
    if (ReviewVisibility.isMineruRegionCandidate(candidate.getSplitEvidence())) {
      throw new ReviewQueryService.DraftNotPublishable(
          "MinerU region duplicate linking is not implemented in this slice");
    }
    Object raw = body.get("question_id");
    if (!(raw instanceof String text)) {
      throw new QuestionEditService.QuestionValidation(
          "missing", "question_id", "Field required", raw);
    }
    UUID questionId;
    try {
      questionId = UUID.fromString(text);
    } catch (IllegalArgumentException error) {
      throw new QuestionEditService.QuestionValidation(
          "uuid_parsing", "question_id", "Input should be a valid UUID", text);
    }
    if (edits.questionVersion(questionId) == null) {
      throw new QuestionNotFound();
    }
    edits.markReviewed(candidateId, "duplicate", identity.userId(), questionId);
    edits.appendAudit(
        candidateId,
        candidate.getImportJobId(),
        identity.userId(),
        identity.role(),
        "review.duplicate_linked",
        null,
        "{\"question_id\": \"" + questionId + "\"}",
        null,
        questionId,
        null);
    edits.clear();
    return reviews.candidateDetail(candidateId);
  }

  /** POST approve：把 legacy 候选发布为正式题并建立试卷关联。 */
  @Transactional
  public ReviewDto.FormalQuestion approve(UUID candidateId, Map<String, Object> body) {
    JwtIdentity.Identity identity = identity();
    QuestionCandidateEntity candidate = mutation(candidateId, identity);
    int version = requiredVersion(body);
    if (candidate.getVersion() == null || candidate.getVersion() != version) {
      throw new CandidateVersionConflict();
    }
    return publishLocked(candidate, identity);
  }

  /**
   * 已锁候选的发布执行体，单条批准与批量批准共用。
   *
   * <p>调用方必须先完成 {@code candidate_for_mutation} 与 version 校验。
   */
  public ReviewDto.FormalQuestion publishLocked(
      QuestionCandidateEntity candidate, JwtIdentity.Identity identity) {
    UUID candidateId = candidate.getId();
    if (ReviewVisibility.isMineruRegionCandidate(candidate.getSplitEvidence())) {
      throw new ReviewQueryService.DraftNotPublishable(
          "MinerU region candidate approval is not implemented in this slice");
    }
    if (!"review_required".equals(candidate.getStatus())) {
      throw new ReviewQueryService.DraftNotPublishable("Candidate is not awaiting review");
    }
    // 缺向量只记录「待刷新」事实，不实现 durable intent（阶段 3）。
    String embeddingVersion = edits.latestEmbeddingVersion(candidateId);
    UUID paperId = edits.jobPaperId(candidate.getImportJobId());
    UUID questionId =
        edits.insertQuestion(
            candidate.getQuestionType(),
            candidate.getStemText(),
            text(candidate.getOptionsJson()),
            candidate.getAnswerText(),
            candidate.getSolutionText(),
            text(candidate.getFormulas()),
            text(candidate.getFigures()),
            candidate.getContentFingerprint(),
            "active",
            candidate.getImportJobId());
    if (embeddingVersion != null) edits.copyEmbedding(candidateId, questionId);
    edits.markReviewed(candidateId, "approved", identity.userId(), null);
    // 同一试卷的来源序号至多一条关联：已有行属于别的候选时按 Python 的 DUPLICATE_PUBLISH 拒绝，
    // 属于本候选时复用它，否则才新建。
    int sourceOrder = candidate.getSourceOrder() == null ? 0 : candidate.getSourceOrder();
    List<Object[]> existingRelations = edits.relationAt(paperId, sourceOrder);
    if (existingRelations.isEmpty()) {
      edits.insertRelation(
          paperId,
          questionId,
          candidateId,
          sourceOrder,
          candidate.getQuestionNo(),
          text(candidate.getPageRange()),
          text(candidate.getMarkdownSpan()),
          text(candidate.getBlockIds()),
          "{\"route\": \"active\"}",
          candidate.getImportJobId());
    } else {
      Object[] relation = existingRelations.get(0);
      UUID owner = (UUID) relation[1];
      // Python 的判据是 relation.candidate_id != candidate.id，因此 candidate_id 为 NULL 的历史行同样算占用。
      if (!candidateId.equals(owner)) throw new DuplicatePublish();
      edits.updateRelation((UUID) relation[0], questionId, candidateId, "{\"route\": \"active\"}");
    }
    edits.appendAudit(
        candidateId,
        candidate.getImportJobId(),
        identity.userId(),
        identity.role(),
        "question.published",
        null,
        "{\"route\": \"active\"}",
        null,
        questionId,
        paperId);
    edits.appendAudit(
        candidateId,
        candidate.getImportJobId(),
        identity.userId(),
        identity.role(),
        "review.approved",
        null,
        "{\"route\": \"required\", \"embedding_pending\": " + (embeddingVersion == null) + "}",
        null,
        questionId,
        paperId);
    edits.clear();
    return reviews.formalQuestion(questionId);
  }

  /** JSONB 值转文本；null 保持 null，写入时由 SQL 侧 CAST 回 jsonb。 */
  private static String text(JsonNode value) {
    return value == null || value.isNull() ? null : value.toString();
  }

  /**
   * 对照 Python {@code candidate_for_mutation}：先走鉴权与锁序列，再取加锁后的候选行。
   *
   * <p>{@link ReviewQueryService#authorizeCandidate} 已经覆盖锁任务、未发布材料的 MinerU 权限、取消任务、
   * 锁试卷、历史结果与结果可见性；这里补上候选行本身的锁。
   */
  /** 供批量审核复用：完成 candidate_for_mutation 与 version 校验后返回加锁候选。 */
  public QuestionCandidateEntity lockedCandidate(UUID candidateId, int version) {
    QuestionCandidateEntity candidate = mutation(candidateId, identity());
    if (candidate.getVersion() == null || candidate.getVersion() != version) {
      throw new CandidateVersionConflict();
    }
    return candidate;
  }

  private QuestionCandidateEntity mutation(UUID candidateId, JwtIdentity.Identity identity) {
    reviews.authorizeCandidate(candidateId, identity);
    if (edits.lockCandidate(candidateId) == null) throw new ReviewQueryService.CandidateNotFound();
    QuestionCandidateEntity candidate = reviews.candidateRow(candidateId);
    if (candidate == null) throw new ReviewQueryService.CandidateNotFound();
    return candidate;
  }

  /** version 必填且为正整数；与 Python 的 {@code Field(ge=1)} 一致。 */
  private static int requiredVersion(Map<String, Object> body) {
    if (!body.containsKey("version")) {
      throw new QuestionEditService.QuestionValidation(
          "missing", "version", "Field required", null);
    }
    Object raw = body.get("version");
    if (!(raw instanceof Integer) && !(raw instanceof Long)) {
      throw new QuestionEditService.QuestionValidation(
          "int_type", "version", "Input should be a valid integer", raw);
    }
    int version = ((Number) raw).intValue();
    if (version < 1) {
      throw new QuestionEditService.QuestionValidation(
          "greater_than_equal", "version", "Input should be greater than or equal to 1", raw);
    }
    return version;
  }

  /** 与 Pydantic {@code extra="forbid"} 一致：只允许 version 与可编辑字段。 */
  private static void rejectUnknownFields(Map<String, Object> body) {
    for (String key : body.keySet()) {
      if (!"version".equals(key) && !CandidateReviewQueries.EDITABLE.contains(key)) {
        throw new QuestionEditService.QuestionValidation(
            "extra_forbidden", key, "Extra inputs are not permitted", body.get(key));
      }
    }
  }

  /** 按字段类型规范化提交值；缺失表示不更新，显式 null 表示清空。 */
  private static Object incoming(String field, Object value, QuestionCandidateEntity candidate) {
    if ("figures".equals(field)) {
      return value == null
          ? null
          : JSON.valueToTree(QuestionFigures.normalize(JSON.valueToTree(value)));
    }
    if (value == null) return null;
    if ("question_type".equals(field)) {
      if (!(value instanceof String text)) {
        throw new QuestionEditService.QuestionValidation(
            "string_type", field, "Input should be a valid string", value);
      }
      if (!QUESTION_TYPES.contains(text)) {
        throw new QuestionEditService.BusinessValidation("Invalid question_type: '" + text + "'");
      }
      return text;
    }
    if ("options_json".equals(field) || "formulas".equals(field)) {
      return JSON.valueToTree(value);
    }
    if (!(value instanceof String text)) {
      throw new QuestionEditService.QuestionValidation(
          "string_type", field, "Input should be a valid string", value);
    }
    return text;
  }

  /** 行锁快照里该字段的当前值。 */
  private static Object current(QuestionCandidateEntity candidate, String field) {
    return switch (field) {
      case "question_type" -> candidate.getQuestionType();
      case "stem_text" -> candidate.getStemText();
      case "options_json" -> candidate.getOptionsJson();
      case "answer_text" -> candidate.getAnswerText();
      case "solution_text" -> candidate.getSolutionText();
      case "formulas" -> candidate.getFormulas();
      default -> candidate.getFigures();
    };
  }

  private static Object effectiveValue(
      Map<String, Object> values, QuestionCandidateEntity candidate, String field) {
    return values.containsKey(field) ? values.get(field) : current(candidate, field);
  }

  /** Python 对 JSONB 值的真假判定：null、空容器、空串、0 与 false 都是假。 */
  private static boolean truthy(Object value) {
    if (value == null) return false;
    if (value instanceof JsonNode node) {
      if (node.isNull()) return false;
      if (node.isArray() || node.isObject()) return node.size() > 0;
      if (node.isTextual()) return !node.asText().isEmpty();
      if (node.isBoolean()) return node.asBoolean();
      if (node.isNumber()) return node.asDouble() != 0.0;
      return true;
    }
    return true;
  }

  private static boolean disjoint(Set<String> left, Set<String> right) {
    Set<String> intersection = new LinkedHashSet<>(left);
    intersection.retainAll(right);
    return intersection.isEmpty();
  }

  /** 当前请求身份；SecurityConfig 已保证受保护入口必然存在身份。 */
  private static JwtIdentity.Identity identity() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id)
      return id;
    return new JwtIdentity.Identity(null, "user");
  }

  /** 候选版本不一致：与 Python {@code assert_version} 的码与消息一致。 */
  public static final class CandidateVersionConflict extends RuntimeException {}

  /** 该来源序号已被别的候选占用：与 Python 同码同消息。 */
  public static final class DuplicatePublish extends RuntimeException {}

  /** 已关联正式题的版本与请求不一致：与 Python 同码同消息。 */
  public static final class FormalQuestionVersionConflict extends RuntimeException {}

  /** 重复关联的目标正式题不存在。 */
  public static final class QuestionNotFound extends RuntimeException {}

  /** 审核负载编码桥：复用 S2-03 的规范化实现，避免第二份实现。 */
  private static final class AuditChangesBridge {
    private static String encode(Map<String, Object> changes) {
      return com.mathagent.backend.domain.AuditChanges.encode(changes);
    }
  }
}
