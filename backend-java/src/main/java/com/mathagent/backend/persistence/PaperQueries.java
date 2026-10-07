/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/PaperQueries.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.math.BigInteger;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/** SQL 只拼静态片段；用户值一律绑定；对照 Python queries.py。没有写入方法。 */
@Repository
public class PaperQueries {
  private final EntityManager em;

  /** 注入 JPA EntityManager；所有语句都在调用方事务内执行。 */
  public PaperQueries(EntityManager em) {
    this.em = em;
  }

  /** 试卷分页查询结果：行、总数与按 paper_id 聚合的题数。 */
  public record Page(List<PaperEntity> papers, long total, Map<UUID, Long> questionCounts) {}

  /** 试卷详情查询结果。 */
  public record Detail(PaperEntity paper, long questionCount) {}

  /** 试卷列表：只返回已有当前结果的试卷，按创建时间倒序分页。 */
  public Page list(PaperFilters f) {
    StringBuilder where = new StringBuilder(" WHERE p.current_result_job_id IS NOT NULL");
    Map<String, Object> params = new HashMap<>();
    if (f.q() != null && !f.q().isEmpty()) {
      where.append(
          " AND (p.paper_title ILIKE :pattern ESCAPE '\\' OR p.source_title ILIKE :pattern ESCAPE '\\' OR p.original_filename ILIKE :pattern ESCAPE '\\')");
      // 先转义反斜杠，再转义 PostgreSQL LIKE 通配符。
      params.put(
          "pattern",
          "%" + f.q().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%");
    }
    add(where, params, "subject", f.subject(), "p.subject");
    add(where, params, "grade", f.grade(), "p.grade");
    add(where, params, "year", f.examYear(), "p.exam_year");
    add(where, params, "region", f.region(), "p.region");
    add(where, params, "examType", f.examType(), "p.exam_type");
    add(where, params, "source", f.source(), "p.source_provider");

    Query totalQuery = bind(em.createNativeQuery("SELECT count(*) FROM papers p" + where), params);
    long total = ((Number) totalQuery.getSingleResult()).longValue();
    BigInteger offset =
        f.page().subtract(BigInteger.ONE).multiply(BigInteger.valueOf(f.pageSize()));
    if (offset.compareTo(BigInteger.valueOf(Integer.MAX_VALUE)) > 0)
      return new Page(List.of(), total, Map.of());
    Query pageQuery =
        bind(
            em.createNativeQuery(
                "SELECT p.* FROM papers p" + where + " ORDER BY p.created_at DESC, p.id DESC",
                PaperEntity.class),
            params);
    pageQuery.setFirstResult(offset.intValueExact());
    pageQuery.setMaxResults(f.pageSize());
    @SuppressWarnings("unchecked")
    List<PaperEntity> papers = pageQuery.getResultList();
    if (papers.isEmpty()) return new Page(papers, total, Map.of());

    // 一次按当前页 paper_id 聚合，避免逐行查询题数（N+1）。
    List<String> markers = new ArrayList<>();
    for (int i = 0; i < papers.size(); i++) markers.add(":id" + i);
    Query countQuery =
        em.createNativeQuery(
            "SELECT paper_id, count(id) FROM paper_questions WHERE paper_id IN ("
                + String.join(",", markers)
                + ") GROUP BY paper_id");
    for (int i = 0; i < papers.size(); i++)
      countQuery.setParameter("id" + i, papers.get(i).getId());
    Map<UUID, Long> counts = new HashMap<>();
    for (Object raw : countQuery.getResultList()) {
      Object[] row = (Object[]) raw;
      counts.put((UUID) row[0], ((Number) row[1]).longValue());
    }
    for (PaperEntity paper : papers) counts.putIfAbsent(paper.getId(), 0L);
    return new Page(papers, total, counts);
  }

  /** 试卷详情：不存在返回 null；允许 current_result_job_id 为空的行。 */
  public Detail detail(UUID id) {
    // 详情允许 current_result_job_id 为 null 的行。
    PaperEntity paper = em.find(PaperEntity.class, id);
    if (paper == null) return null;
    Query query =
        em.createNativeQuery("SELECT count(id) FROM paper_questions WHERE paper_id = :paperId");
    query.setParameter("paperId", id);
    return new Detail(paper, ((Number) query.getSingleResult()).longValue());
  }

  /** 记录存在性：这些入口在 Python 里都先走 paper_or_404。 */
  public boolean exists(UUID paperId) {
    Query query = em.createNativeQuery("SELECT id FROM papers WHERE id = :paperId");
    query.setParameter("paperId", paperId);
    return !query.getResultList().isEmpty();
  }

  /** 试卷题目行：候选用外连接读取，因此候选相关字段可空。 */
  public record QuestionRow(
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

  /** 处理历史行：含当前结果指针判定所需的时间戳与父任务。 */
  public record HistoryRow(
      UUID id,
      String jobType,
      String status,
      String stage,
      double progress,
      String errorCode,
      UUID parentJobId,
      boolean currentResult,
      OffsetDateTime startedAt,
      OffsetDateTime finishedAt,
      OffsetDateTime createdAt) {}

  /** 试卷题目：source_order、paper_questions.id 保序；候选用外连接（可能为空）。 */
  public List<QuestionRow> questions(UUID paperId) {
    Query query =
        em.createNativeQuery(
            "SELECT q.id, q.question_number, pq.source_order, pq.question_no, q.question_type::text,"
                + " q.stem_text, q.quality_status::text, c.id, c.status::text,"
                + " c.duplicate_of_question_id"
                + " FROM paper_questions pq JOIN questions q ON q.id = pq.question_id"
                + " LEFT JOIN question_candidates c ON c.id = pq.candidate_id"
                + " WHERE pq.paper_id = :paperId ORDER BY pq.source_order, pq.id");
    query.setParameter("paperId", paperId);
    List<QuestionRow> rows = new ArrayList<>();
    for (Object raw : query.getResultList()) {
      Object[] row = (Object[]) raw;
      rows.add(
          new QuestionRow(
              (UUID) row[0],
              ((Number) row[1]).longValue(),
              ((Number) row[2]).intValue(),
              (String) row[3],
              (String) row[4],
              (String) row[5],
              (String) row[6],
              (UUID) row[7],
              (String) row[8],
              (UUID) row[9]));
    }
    return rows;
  }

  /** 处理历史：created_at 倒序、同时间按 id 倒序；is_current_result 由当前结果指针判定。 */
  public List<HistoryRow> processingHistory(UUID paperId) {
    Query query =
        em.createNativeQuery(
            "SELECT j.id, j.job_type::text, j.status::text, j.current_stage::text, j.progress,"
                + " j.error_code, j.parent_job_id, j.created_at, j.started_at, j.finished_at,"
                + " p.current_result_job_id"
                + " FROM import_jobs j JOIN papers p ON p.id = j.paper_id"
                + " WHERE j.paper_id = :paperId ORDER BY j.created_at DESC, j.id DESC");
    query.setParameter("paperId", paperId);
    List<HistoryRow> rows = new ArrayList<>();
    for (Object raw : query.getResultList()) {
      Object[] row = (Object[]) raw;
      UUID id = (UUID) row[0];
      rows.add(
          new HistoryRow(
              id,
              (String) row[1],
              (String) row[2],
              (String) row[3],
              row[4] == null ? 0.0 : ((Number) row[4]).doubleValue(),
              (String) row[5],
              (UUID) row[6],
              id.equals(row[10]),
              // 列序：8=created_at, 9=started_at, 10=finished_at（1 基）；记录序是 started/finished/created。
              timestamp(row[8]),
              timestamp(row[9]),
              timestamp(row[7])));
    }
    return rows;
  }

  /**
   * 原生标量查询里 timestamptz 由 Hibernate 推断成 {@link Instant}（直接 JDBC 是 Timestamp）；统一换算成 UTC 的
   * OffsetDateTime，与 Python 的 tz-aware UTC datetime 序列化一致（"+00:00"）。
   */
  private static OffsetDateTime timestamp(Object value) {
    if (value == null) return null;
    if (value instanceof Instant instant) return instant.atOffset(ZoneOffset.UTC);
    if (value instanceof OffsetDateTime offset) return offset;
    if (value instanceof java.sql.Timestamp stamp)
      return stamp.toInstant().atOffset(ZoneOffset.UTC);
    throw new IllegalStateException("UNEXPECTED_TIMESTAMP_TYPE");
  }

  /** 审计事件：paper_id 或 (entity_type='paper' AND entity_id) 命中，同一时间按 id 倒序。 */
  public List<AuditEventEntity> auditEvents(UUID paperId) {
    Query query =
        em.createNativeQuery(
            "SELECT a.* FROM audit_events a WHERE a.paper_id = :paperId"
                + " OR (a.entity_type = 'paper' AND a.entity_id = :paperId)"
                + " ORDER BY a.created_at DESC, a.id DESC",
            AuditEventEntity.class);
    query.setParameter("paperId", paperId);
    @SuppressWarnings("unchecked")
    List<AuditEventEntity> rows = query.getResultList();
    return rows;
  }

  /** 值非空时才追加等值条件并绑定参数，保证 SQL 片段全部是静态文本。 */
  private static void add(
      StringBuilder where, Map<String, Object> params, String name, Object value, String column) {
    if (value != null) {
      where.append(" AND ").append(column).append(" = :").append(name);
      params.put(name, value);
    }
  }

  /** 批量绑定命名参数，返回同一 Query 以便链式使用。 */
  private static Query bind(Query query, Map<String, Object> params) {
    params.forEach(query::setParameter);
    return query;
  }
}
