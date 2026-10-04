/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/QuestionDeletionService.java）。
 */
package com.mathagent.backend.application;

import com.mathagent.backend.persistence.QuestionEditQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 正式题删除，对照 Python {@code app/services/questions/deletion.py} 的 {@code delete_question}。
 *
 * <p>题库中的题目由多份试卷共享，删除后同时从引用它的试卷中移除，因此响应返回被解除的试卷数量与 id 列表。 顺序固定：管理员判定 → 锁题目行 → 记录受影响试卷 → 解除重复候选引用 →
 * 解除试卷引用 → 审计 → 删题。 {@code paper_questions.question_id} 是 {@code ondelete=RESTRICT}，必须先解除引用再删本体。
 */
@Service
public class QuestionDeletionService {
  private final QuestionEditQueries edits;

  /** 注入题目写路径。 */
  public QuestionDeletionService(QuestionEditQueries edits) {
    this.edits = edits;
  }

  /** 删除正式题并解除其试卷引用；仅管理员可执行。 */
  @Transactional
  public Map<String, Object> delete(UUID questionId) {
    JwtIdentity.Identity actor = identity();
    if (!"admin".equals(actor.role())) throw new AdminRequired();
    if (edits.lockRow(questionId) == null) {
      throw new QuestionQueryService.QuestionNotFound();
    }
    List<UUID> paperIds = edits.detachedPaperIds(questionId);
    List<String> detached = paperIds.stream().map(UUID::toString).toList();
    edits.clearDuplicateReferences(questionId);
    edits.appendDeletionAudit(
        questionId,
        actor.userId(),
        actor.role(),
        "{\"detached_papers\": "
            + detached.size()
            + ", \"paper_ids\": "
            + jsonArray(detached)
            + "}");
    edits.deleteQuestion(questionId);
    Map<String, Object> result = new LinkedHashMap<>();
    result.put("detached_papers", detached.size());
    result.put("paper_ids", detached);
    return result;
  }

  /** 把字符串列表写成 JSON 数组文本，供审计 evidence 使用。 */
  private static String jsonArray(List<String> values) {
    StringBuilder output = new StringBuilder("[");
    for (int index = 0; index < values.size(); index++) {
      if (index > 0) output.append(',');
      output.append('"').append(values.get(index)).append('"');
    }
    return output.append(']').toString();
  }

  /** 当前请求身份；SecurityConfig 已保证受保护入口必然存在身份。 */
  private static JwtIdentity.Identity identity() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id)
      return id;
    return new JwtIdentity.Identity(null, "user");
  }

  /** 非管理员删除题目：与 Python {@code require_admin} 同码同消息。 */
  public static final class AdminRequired extends RuntimeException {}
}
