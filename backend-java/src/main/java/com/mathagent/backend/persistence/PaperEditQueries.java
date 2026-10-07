/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/PaperEditQueries.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/**
 * 试卷编辑的写路径 SQL，对照 Python {@code app/services/papers/editing.py}。
 *
 * <p>行锁与 UPDATE 用原生标量语句：{@link PaperEntity} 是只读投影（{@code @Immutable}），不承担写入。只在至少一个字段变化时发出 UPDATE，因此
 * no-op 请求不会递增 version —— 与 SQLAlchemy 只在脏字段存在时才发 UPDATE 的行为一致。
 */
@Repository
public class PaperEditQueries {
  /** 行锁下的当前试卷字段快照，用于差量计算。 */
  public record Locked(
      int version,
      String paperTitle,
      String subject,
      String stage,
      String grade,
      String semester,
      Integer examYear,
      String region,
      String examType) {}

  private static final List<String> COLUMNS =
      List.of(
          "paper_title",
          "subject",
          "stage",
          "grade",
          "semester",
          "exam_year",
          "region",
          "exam_type");

  private final EntityManager em;

  /** 注入 JPA EntityManager；所有语句都在调用方事务内执行。 */
  public PaperEditQueries(EntityManager em) {
    this.em = em;
  }

  /** 锁住试卷行并返回字段快照；不存在时返回 null。 */
  public Locked lockRow(UUID paperId) {
    Query query =
        em.createNativeQuery(
            "SELECT version, paper_title, subject, stage, grade, semester, exam_year, region,"
                + " exam_type FROM papers WHERE id = :paperId FOR UPDATE");
    query.setParameter("paperId", paperId);
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    return new Locked(
        ((Number) row[0]).intValue(),
        (String) row[1],
        (String) row[2],
        (String) row[3],
        (String) row[4],
        (String) row[5],
        row[6] == null ? null : ((Number) row[6]).intValue(),
        (String) row[7],
        (String) row[8]);
  }

  /** 只更新发生变化的列，并递增 version 与刷新 updated_at；values 为空时不发语句。 */
  public void applyUpdate(UUID paperId, Map<String, Object> values) {
    if (values.isEmpty()) return;
    List<String> assignments = new ArrayList<>();
    Map<String, Object> params = new LinkedHashMap<>();
    for (String column : COLUMNS) {
      if (!values.containsKey(column)) continue;
      assignments.add(column + " = :" + column);
      params.put(column, values.get(column));
    }
    assignments.add("updated_at = now()");
    assignments.add("version = version + 1");
    Query query =
        em.createNativeQuery(
            "UPDATE papers SET " + String.join(", ", assignments) + " WHERE id = :paperId");
    params.forEach(query::setParameter);
    query.setParameter("paperId", paperId);
    query.executeUpdate();
  }

  /** 追加一条试卷审计事件；changes 为 null 时写 SQL NULL，与 Python 的 {@code changes or None} 一致。 */
  public void appendAudit(UUID paperId, UUID actorUserId, String actorRole, String changesJson) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO audit_events (id, entity_type, entity_id, paper_id, action,"
                + " actor_user_id, actor_role, changes) VALUES (gen_random_uuid(), 'paper',"
                + " :paperId, :paperId, 'paper.updated', :actorUserId, :actorRole,"
                + " CAST(:changes AS jsonb))");
    query.setParameter("paperId", paperId);
    query.setParameter("actorUserId", actorUserId);
    query.setParameter("actorRole", actorRole);
    query.setParameter("changes", changesJson);
    query.executeUpdate();
  }
}
