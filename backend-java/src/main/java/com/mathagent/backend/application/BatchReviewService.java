/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/BatchReviewService.java）。
 */
package com.mathagent.backend.application;

import com.mathagent.backend.persistence.CandidateReviewQueries;
import com.mathagent.backend.persistence.QuestionCandidateEntity;
import com.mathagent.backend.security.JwtIdentity;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 批量审核的全批原子性，对照 Python {@code app/api/reviews.py} 的 {@code batch_reviews}。
 *
 * <p>顺序照搬 Python：先做整体校验（重复 id、delete 需管理员），**再按 {@code str(id)} 排序把每一条都锁住并
 * 校验版本与状态**，只有全部通过才开始执行。任何一条失败整批回滚，UI 不会看到部分成功。
 */
@Service
public class BatchReviewService {
  /** 允许的批量动作。 */
  private static final Set<String> ACTIONS = Set.of("approve", "reject", "delete");

  /** 一次批量最多 100 条，与 Python {@code Field(max_length=100)} 一致。 */
  private static final int MAX_ITEMS = 100;

  private final CandidateReviewService candidates;
  private final CandidateReviewQueries edits;

  /** 注入单条候选服务（复用其已锁执行体）与写路径。 */
  public BatchReviewService(CandidateReviewService candidates, CandidateReviewQueries edits) {
    this.candidates = candidates;
    this.edits = edits;
  }

  /** POST /reviews/batch：全批原子地通过、拒绝或删除候选题。 */
  @Transactional
  public Map<String, Object> batch(Map<String, Object> body) {
    JwtIdentity.Identity identity = identity();
    String action = action(body);
    List<Map<String, Object>> items = items(body);
    if (items.size() < 1 || items.size() > MAX_ITEMS) {
      throw new QuestionEditService.QuestionValidation(
          "too_short", "items", "List should have at least 1 item after validation", items.size());
    }
    // 重复 id 是请求错误，必须在任何加锁之前拒绝。
    Set<String> seen = new java.util.LinkedHashSet<>();
    for (Map<String, Object> item : items) {
      if (!seen.add(String.valueOf(item.get("id")))) {
        throw new QuestionEditService.BusinessValidation("Duplicate candidate IDs");
      }
    }
    if ("delete".equals(action) && !"admin".equals(identity.role())) {
      throw new QuestionValidation403("Administrator permission required");
    }
    String reason = body.get("reason") instanceof String text ? text.strip() : "";

    // 第一阶段：按 id 排序逐条加锁并校验；任何一条不合格都在这里抛出，前面已锁的行随事务回滚。
    TreeMap<String, Map<String, Object>> sorted = new TreeMap<>();
    for (Map<String, Object> item : items) sorted.put(String.valueOf(item.get("id")), item);
    List<QuestionCandidateEntity> locked = new ArrayList<>();
    for (Map.Entry<String, Map<String, Object>> entry : sorted.entrySet()) {
      Map<String, Object> item = entry.getValue();
      QuestionCandidateEntity candidate =
          candidates.lockedCandidate(uuid(item.get("id")), intValue(item.get("version")));
      UUID linked = edits.lockLinkedQuestion(candidate.getId());
      boolean required = "review_required".equals(candidate.getStatus()) && linked == null;
      boolean provisional = false;
      if (!required && "approved".equals(candidate.getStatus()) && linked != null) {
        provisional = "provisional".equals(edits.questionQualityStatus(linked));
      }
      if (!required && !provisional) {
        throw new CandidateReviewService.CandidateVersionConflict();
      }
      if (provisional && intValue(item.get("question_version")) != edits.questionVersion(linked)) {
        throw new CandidateReviewService.FormalQuestionVersionConflict();
      }
      if ("delete".equals(action) && !required) {
        throw new QuestionEditService.BusinessValidation(
            "Only unpublished candidates can be deleted");
      }
      locked.add(candidate);
    }

    // 第二阶段：全部校验通过后逐条执行。
    for (QuestionCandidateEntity candidate : locked) {
      switch (action) {
        case "approve" -> candidates.publishLocked(candidate, identity);
        case "reject" -> candidates.rejectLocked(candidate, identity, reason);
        default -> {
          edits.appendAudit(
              candidate.getId(),
              candidate.getImportJobId(),
              identity.userId(),
              identity.role(),
              "review.deleted",
              null,
              "{\"route\": \"required\"}",
              null,
              null,
              null);
          edits.deleteCandidate(candidate.getId());
        }
      }
    }
    Map<String, Object> result = new LinkedHashMap<>();
    result.put("action", action);
    result.put("processed", locked.size());
    return result;
  }

  /** 动作必须是三个字面量之一，否则按 Pydantic 的 literal 语义拒绝。 */
  private static String action(Map<String, Object> body) {
    if (!body.containsKey("action")) {
      throw new QuestionEditService.QuestionValidation("missing", "action", "Field required", null);
    }
    Object raw = body.get("action");
    if (!(raw instanceof String text) || !ACTIONS.contains(text)) {
      throw new QuestionEditService.QuestionValidation(
          "literal_error", "action", "Input should be 'approve', 'reject' or 'delete'", raw);
    }
    return text;
  }

  @SuppressWarnings("unchecked")
  private static List<Map<String, Object>> items(Map<String, Object> body) {
    if (!body.containsKey("items")) {
      throw new QuestionEditService.QuestionValidation("missing", "items", "Field required", null);
    }
    Object raw = body.get("items");
    if (!(raw instanceof List<?> list)) {
      throw new QuestionEditService.QuestionValidation(
          "list_type", "items", "Input should be a valid list", raw);
    }
    List<Map<String, Object>> items = new ArrayList<>();
    for (Object item : list) {
      if (!(item instanceof Map<?, ?> map)) {
        throw new QuestionEditService.QuestionValidation(
            "model_type", "items", "Input should be a valid dictionary", item);
      }
      items.add((Map<String, Object>) map);
    }
    return items;
  }

  private static UUID uuid(Object raw) {
    try {
      return UUID.fromString(String.valueOf(raw));
    } catch (IllegalArgumentException error) {
      throw new QuestionEditService.QuestionValidation(
          "uuid_parsing", "id", "Input should be a valid UUID", raw);
    }
  }

  private static int intValue(Object raw) {
    if (!(raw instanceof Number number)) {
      throw new QuestionEditService.QuestionValidation(
          "int_type", "version", "Input should be a valid integer", raw);
    }
    return number.intValue();
  }

  /** 当前请求身份；SecurityConfig 已保证受保护入口必然存在身份。 */
  private static JwtIdentity.Identity identity() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id)
      return id;
    return new JwtIdentity.Identity(null, "user");
  }

  /** 非管理员执行 delete：与 Python {@code require_admin} 同码同消息。 */
  public static final class QuestionValidation403 extends RuntimeException {
    /** 记录面向调用方的消息。 */
    public QuestionValidation403(String message) {
      super(message);
    }
  }
}
