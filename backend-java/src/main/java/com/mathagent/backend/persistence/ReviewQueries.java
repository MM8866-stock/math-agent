/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/ReviewQueries.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/**
 * 审核读取的 SQL，对照 Python {@code app/api/reviews.py} 的 {@code _review_rows_statement} 与 {@code
 * app/services/questions/source_review.py} 的 {@code reviewable_job_clause} / {@code
 * mineru_review_visibility}。
 *
 * <p>只拼静态片段，用户值一律绑定；候选变更路径的 {@code SELECT … FOR UPDATE} 由本类提供，服务层决定调用顺序。
 */
@Repository
public class ReviewQueries {
  /** 候选项与它所在任务/试卷/正式题的标量投影。 */
  public record Row(
      UUID candidateId,
      UUID jobId,
      UUID paperId,
      String paperTitle,
      UUID standardFileId,
      String sourceUrl,
      UUID relationId,
      UUID questionId) {}

  private static final String FROM =
      " FROM question_candidates c"
          + " JOIN import_jobs j ON j.id = c.import_job_id"
          + " JOIN import_batches b ON b.id = j.batch_id"
          + " JOIN papers p ON p.id = j.paper_id"
          + " LEFT JOIN paper_questions pq ON pq.candidate_id = c.id"
          + " LEFT JOIN questions q ON q.id = pq.question_id";

  /** 当前正式结果，或最新一份尚未替换正式关联的新版待审结果。 */
  private static final String REVIEWABLE =
      " (j.id = p.current_result_job_id OR j.id IN ("
          + " SELECT DISTINCT ON (j2.paper_id) j2.id FROM import_jobs j2"
          + " WHERE (j2.stage_inputs->>'pipeline_version') IN ('mineru-region-v1','zjw-question-llm-v1')"
          + " AND j2.status::text IN ('running','succeeded')"
          + " AND ((j2.stage_states->'routing'->>'status') IN ('awaiting_human_review','succeeded')"
          + " OR (j2.stage_states->'extracting_questions'->>'status') = 'succeeded')"
          + " AND ((j2.stage_inputs->>'pipeline_version') = 'zjw-question-llm-v1'"
          + " OR (j2.stage_outputs->'question_review'->>'status') IS NULL"
          + " OR (j2.stage_outputs->'question_review'->>'status') IN ('awaiting','pending',''))"
          + " ORDER BY j2.paper_id, j2.created_at DESC, j2.id DESC))";

  private final EntityManager em;

  /** 注入 JPA EntityManager；所有语句都在调用方事务内执行。 */
  public ReviewQueries(EntityManager em) {
    this.em = em;
  }

  /** 审核列表的候选 id：可见性 + 路由 + 试卷/题型过滤，按 created_at,id 升序。 */
  public List<UUID> candidateIds(String where, Map<String, Object> params, int offset, int limit) {
    Query query =
        bind(
            em.createNativeQuery("SELECT c.id" + FROM + where + " ORDER BY c.created_at, c.id"),
            params);
    query.setFirstResult(offset);
    query.setMaxResults(limit);
    List<UUID> ids = new ArrayList<>();
    for (Object raw : query.getResultList()) ids.add((UUID) raw);
    return ids;
  }

  /** 审核列表总数，与候选 id 用同一组过滤条件。 */
  public long count(String where, Map<String, Object> params) {
    Query query = bind(em.createNativeQuery("SELECT count(*)" + FROM + where), params);
    return ((Number) query.getSingleResult()).longValue();
  }

  /** 构造列表的 WHERE 子句与绑定参数。 */
  public Map<String, Object> listParams(
      String route, UUID paperId, String questionType, UUID userId, boolean admin) {
    Map<String, Object> params = new HashMap<>();
    StringBuilder where = new StringBuilder(" WHERE ").append(REVIEWABLE).append(" AND ");
    where.append(visibility(admin));
    if (!admin && userId != null) params.put("userId", userId);
    if ("required".equals(route)) {
      where.append(" AND c.status::text = 'review_required'");
    } else if ("provisional".equals(route)) {
      where.append(" AND c.status::text = 'approved' AND q.quality_status::text = 'provisional'");
    } else {
      where.append(
          " AND (c.status::text = 'review_required'"
              + " OR (c.status::text = 'approved' AND q.quality_status::text = 'provisional'))");
    }
    if (paperId != null) {
      where.append(" AND p.id = :paperId");
      params.put("paperId", paperId);
    }
    if (questionType != null) {
      where.append(" AND c.question_type::text = :questionType");
      params.put("questionType", questionType);
    }
    return Map.of("where", where.toString(), "params", params);
  }

  /** 审核上下文行：命中可见性过滤时返回该候选的标量投影。 */
  public Row context(UUID candidateId, UUID userId, boolean admin) {
    Map<String, Object> params = new HashMap<>();
    StringBuilder where =
        new StringBuilder(" WHERE c.id = :candidateId AND ").append(REVIEWABLE).append(" AND ");
    where.append(visibility(admin));
    if (!admin && userId != null) params.put("userId", userId);
    params.put("candidateId", candidateId);
    return singleRow(where.toString(), params);
  }

  /** 候选的标量投影（不加可见性过滤），供变更路径的授权与历史判定使用。 */
  public Row row(UUID candidateId) {
    Map<String, Object> params = new HashMap<>();
    params.put("candidateId", candidateId);
    return singleRow(" WHERE c.id = :candidateId", params);
  }

  /** 任务是否仍是可审核的当前结果或最新待审结果。 */
  public boolean jobVisible(UUID jobId) {
    Query query =
        em.createNativeQuery(
            "SELECT j.id FROM import_jobs j JOIN papers p ON p.id = j.paper_id"
                + " WHERE j.id = :jobId AND "
                + REVIEWABLE);
    query.setParameter("jobId", jobId);
    return !query.getResultList().isEmpty();
  }

  /** 锁内读取任务，避免拿到取消前的旧对象。 */
  public ImportJobEntity lockJob(UUID jobId) {
    Query query =
        em.createNativeQuery(
            "SELECT j.* FROM import_jobs j WHERE j.id = :jobId FOR UPDATE", ImportJobEntity.class);
    query.setParameter("jobId", jobId);
    @SuppressWarnings("unchecked")
    List<ImportJobEntity> rows = query.getResultList();
    return rows.isEmpty() ? null : rows.get(0);
  }

  /** 锁内读取试卷。 */
  public PaperEntity lockPaper(UUID paperId) {
    Query query =
        em.createNativeQuery(
            "SELECT p.* FROM papers p WHERE p.id = :paperId FOR UPDATE", PaperEntity.class);
    query.setParameter("paperId", paperId);
    @SuppressWarnings("unchecked")
    List<PaperEntity> rows = query.getResultList();
    return rows.isEmpty() ? null : rows.get(0);
  }

  /** 候选本身（不加锁），不存在时返回 null。 */
  public QuestionCandidateEntity candidate(UUID candidateId) {
    return em.find(QuestionCandidateEntity.class, candidateId);
  }

  /**
   * 原生写之后读回候选：先清掉一级缓存再查。
   *
   * <p>{@code markReviewed} / {@code applyUpdate} 都是原生 UPDATE，绕过持久化上下文；如果之前已经 {@code em.find}
   * 过同一行，一级缓存里仍是改前的实体，直接读回会把旧状态写进响应体。
   */
  public QuestionCandidateEntity freshCandidate(UUID candidateId) {
    em.clear();
    return em.find(QuestionCandidateEntity.class, candidateId);
  }

  /** 批次创建者，用于未发布材料的授权判定。 */
  public ImportBatchEntity batch(UUID batchId) {
    return batchId == null ? null : em.find(ImportBatchEntity.class, batchId);
  }

  private Row singleRow(String where, Map<String, Object> params) {
    Query query =
        bind(
            em.createNativeQuery(
                "SELECT c.id, j.id, p.id, p.paper_title, p.standard_file_id, p.source_url,"
                    + " pq.id, pq.question_id"
                    + FROM
                    + where
                    + " LIMIT 1"),
            params);
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    return new Row(
        (UUID) row[0],
        (UUID) row[1],
        (UUID) row[2],
        (String) row[3],
        (UUID) row[4],
        (String) row[5],
        (UUID) row[6],
        (UUID) row[7]);
  }

  /**
   * 未发布材料的可见性片段：历史审核队列仍共享，新版未发布结果按任务所有者收窄。
   *
   * <p>管理员返回恒真；否则等于 Python 的 {@code legacy OR (initial_import AND created_by)}。
   */
  private static String visibility(boolean admin) {
    if (admin) return " TRUE";
    return " ((j.stage_inputs->>'pipeline_version') IS NULL"
        + " OR (j.stage_inputs->>'pipeline_version') NOT IN"
        + " ('mineru-region-v1','zjw-question-llm-v1')"
        + " OR (j.job_type::text = 'initial_import' AND b.created_by = :userId))";
  }

  private static Query bind(Query query, Map<String, Object> params) {
    params.forEach(query::setParameter);
    return query;
  }
}
