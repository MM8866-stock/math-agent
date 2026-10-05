/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/PaperDeletionQueries.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/**
 * 试卷与导入结果删除的写路径 SQL，对照 Python {@code app/services/imports/deletion.py}。
 *
 * <p>锁序与语句顺序都不能改：先锁 jobs 再锁 paper 并重扫，删除前先解除外键引用，删文件前先锁 File 行再重查 引用。这些都是并发正确性所在，不是风格问题。
 */
@Repository
public class PaperDeletionQueries {
  /** 被删除任务的状态标记。 */
  private static final String RESULT_DELETED = "result_deleted";

  private final EntityManager em;

  /** 注入 JPA EntityManager；所有语句都在调用方事务内执行。 */
  public PaperDeletionQueries(EntityManager em) {
    this.em = em;
  }

  /** 锁住某试卷的全部任务，按 id 升序；返回任务 id 列表。 */
  public List<UUID> lockJobs(UUID paperId) {
    Query query =
        em.createNativeQuery(
            "SELECT id FROM import_jobs WHERE paper_id = :paperId ORDER BY id FOR UPDATE");
    query.setParameter("paperId", paperId);
    List<UUID> ids = new ArrayList<>();
    for (Object row : query.getResultList()) ids.add((UUID) row);
    return ids;
  }

  /** 锁住试卷行；不存在返回 null。 */
  public PaperRow lockPaper(UUID paperId) {
    Query query =
        em.createNativeQuery(
            "SELECT id, current_result_job_id, created_by_job_id, standard_file_id FROM papers"
                + " WHERE id = :paperId FOR UPDATE");
    query.setParameter("paperId", paperId);
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    return new PaperRow((UUID) row[0], (UUID) row[1], (UUID) row[2], (UUID) row[3]);
  }

  /** 试卷的锁定投影。 */
  public record PaperRow(
      UUID id, UUID currentResultJobId, UUID createdByJobId, UUID standardFileId) {}

  /** 任务的状态与批次；用于筛选可删的历史结果。 */
  public record JobRow(UUID id, String status, UUID batchId) {}

  /** 按 paper 读任务状态，按 (created_at, id) 升序。 */
  public List<JobRow> jobsOfPaper(UUID paperId) {
    Query query =
        em.createNativeQuery(
            "SELECT id, status::text, batch_id FROM import_jobs WHERE paper_id = :paperId"
                + " ORDER BY created_at, id");
    query.setParameter("paperId", paperId);
    List<JobRow> rows = new ArrayList<>();
    for (Object raw : query.getResultList()) {
      Object[] row = (Object[]) raw;
      rows.add(new JobRow((UUID) row[0], (String) row[1], (UUID) row[2]));
    }
    return rows;
  }

  /** 任务的状态。 */
  public String jobStatus(UUID jobId) {
    Query query = em.createNativeQuery("SELECT status::text FROM import_jobs WHERE id = :id");
    query.setParameter("id", jobId);
    List<?> rows = query.getResultList();
    return rows.isEmpty() ? null : (String) rows.get(0);
  }

  /** 该试卷关联的题号。 */
  public Set<UUID> questionIdsOfPaper(UUID paperId) {
    Query query =
        em.createNativeQuery("SELECT question_id FROM paper_questions WHERE paper_id = :paperId");
    query.setParameter("paperId", paperId);
    return collect(query);
  }

  /** 这批任务创建过的题号。 */
  public Set<UUID> questionIdsCreatedByJobs(List<UUID> jobIds) {
    if (jobIds.isEmpty()) return Set.of();
    Query query =
        em.createNativeQuery(
            "SELECT id FROM questions WHERE created_by_job_id IN (" + markers(jobIds) + ")");
    bindMarkers(query, jobIds);
    return collect(query);
  }

  /** 某个任务的题目 id：该任务关联的题加上它创建过的题。 */
  public Set<UUID> questionIdsOfJob(UUID jobId) {
    Query query =
        em.createNativeQuery(
            "SELECT pq.question_id FROM paper_questions pq JOIN import_jobs j"
                + " ON j.paper_id = pq.paper_id WHERE j.id = :jobId");
    query.setParameter("jobId", jobId);
    Set<UUID> ids = collect(query);
    ids.addAll(questionIdsCreatedByJobs(List.of(jobId)));
    return ids;
  }

  /** 该批任务的产物所引用到的题号。 */
  public Set<UUID> referencedQuestionIds(List<UUID> jobIds) {
    if (jobIds.isEmpty()) return Set.of();
    Query query =
        em.createNativeQuery(
            "SELECT DISTINCT qfr.question_id FROM question_figure_references qfr"
                + " JOIN processing_artifacts pa ON pa.id = qfr.artifact_id"
                + " WHERE pa.import_job_id IN ("
                + markers(jobIds)
                + ")");
    bindMarkers(query, jobIds);
    return collect(query);
  }

  /** 该题是否还有本次删除之外的试卷引用。 */
  public boolean hasRetainedPaperReference(
      UUID questionId, List<UUID> deletedLinkJobIds, UUID deletedPaperId) {
    StringBuilder sql =
        new StringBuilder("SELECT id FROM paper_questions WHERE question_id = :questionId");
    if (!deletedLinkJobIds.isEmpty()) {
      sql.append(
          " AND (linked_by_job_id IS NULL OR linked_by_job_id NOT IN ("
              + markers(deletedLinkJobIds)
              + "))");
    }
    if (deletedPaperId != null) sql.append(" AND paper_id <> :paperId");
    sql.append(" LIMIT 1");
    Query query = em.createNativeQuery(sql.toString());
    query.setParameter("questionId", questionId);
    if (!deletedLinkJobIds.isEmpty()) bindMarkers(query, deletedLinkJobIds);
    if (deletedPaperId != null) query.setParameter("paperId", deletedPaperId);
    return !query.getResultList().isEmpty();
  }

  /** 该题是否仍被任何试卷引用。 */
  public boolean isQuestionReferenced(UUID questionId) {
    Query query =
        em.createNativeQuery(
            "SELECT id FROM paper_questions WHERE question_id = :questionId LIMIT 1");
    query.setParameter("questionId", questionId);
    return !query.getResultList().isEmpty();
  }

  /** 解除该试卷的全部题目引用。 */
  public void unlinkPaperQuestions(UUID paperId) {
    Query query = em.createNativeQuery("DELETE FROM paper_questions WHERE paper_id = :paperId");
    query.setParameter("paperId", paperId);
    query.executeUpdate();
  }

  /** 解除这批任务创建的题目引用。 */
  public void unlinkQuestionsLinkedByJobs(List<UUID> jobIds) {
    if (jobIds.isEmpty()) return;
    Query query =
        em.createNativeQuery(
            "DELETE FROM paper_questions WHERE linked_by_job_id IN (" + markers(jobIds) + ")");
    bindMarkers(query, jobIds);
    query.executeUpdate();
  }

  /** 删除这批任务的候选，返回删除条数。 */
  public int deleteCandidates(List<UUID> jobIds) {
    if (jobIds.isEmpty()) return 0;
    Query query =
        em.createNativeQuery(
            "DELETE FROM question_candidates WHERE import_job_id IN (" + markers(jobIds) + ")");
    bindMarkers(query, jobIds);
    return query.executeUpdate();
  }

  /** 统计这批任务的候选数，按任务分组。 */
  public java.util.Map<UUID, Integer> candidateCounts(List<UUID> jobIds) {
    java.util.Map<UUID, Integer> counts = new java.util.LinkedHashMap<>();
    if (jobIds.isEmpty()) return counts;
    Query query =
        em.createNativeQuery(
            "SELECT import_job_id, count(id) FROM question_candidates"
                + " WHERE import_job_id IN ("
                + markers(jobIds)
                + ") GROUP BY import_job_id");
    bindMarkers(query, jobIds);
    for (Object raw : query.getResultList()) {
      Object[] row = (Object[]) raw;
      counts.put((UUID) row[0], ((Number) row[1]).intValue());
    }
    return counts;
  }

  /** 把指向该题的候选解引用并回填证据；返回处理条数。 */
  public int clearDuplicateReferences(UUID questionId) {
    Query query =
        em.createNativeQuery(
            "UPDATE question_candidates SET duplicate_of_question_id = NULL,"
                + " duplicate_evidence = coalesce(duplicate_evidence, '{}'::jsonb)"
                + " || jsonb_build_object('deleted_question_id', CAST(:questionId AS text))"
                + " WHERE duplicate_of_question_id = :questionId");
    query.setParameter("questionId", questionId);
    return query.executeUpdate();
  }

  /** 删除题目行。 */
  public void deleteQuestion(UUID questionId) {
    Query query = em.createNativeQuery("DELETE FROM questions WHERE id = :questionId");
    query.setParameter("questionId", questionId);
    query.executeUpdate();
  }

  /** 清空试卷的三个外键引用；删文件前必须先做，否则违反 papers_standard_file_id_fkey。 */
  public void clearPaperReferences(UUID paperId) {
    Query query =
        em.createNativeQuery(
            "UPDATE papers SET current_result_job_id = NULL, created_by_job_id = NULL,"
                + " standard_file_id = NULL WHERE id = :paperId");
    query.setParameter("paperId", paperId);
    query.executeUpdate();
  }

  /** 该批任务的产物 id 与其文件 id。 */
  public List<UUID> artifactFileIds(List<UUID> jobIds) {
    if (jobIds.isEmpty()) return List.of();
    Query query =
        em.createNativeQuery(
            "SELECT file_id FROM processing_artifacts WHERE import_job_id IN ("
                + markers(jobIds)
                + ")");
    bindMarkers(query, jobIds);
    List<UUID> ids = new ArrayList<>();
    for (Object row : query.getResultList()) ids.add((UUID) row);
    return ids;
  }

  /** 该批任务的产物条数。 */
  public int artifactCount(List<UUID> jobIds) {
    if (jobIds.isEmpty()) return 0;
    Query query =
        em.createNativeQuery(
            "SELECT count(id) FROM processing_artifacts WHERE import_job_id IN ("
                + markers(jobIds)
                + ")");
    bindMarkers(query, jobIds);
    return ((Number) query.getSingleResult()).intValue();
  }

  /** 删切题检查点：它的外键会挡住产物删除。 */
  public void deleteSplitWindows(List<UUID> jobIds) {
    if (jobIds.isEmpty()) return;
    Query query =
        em.createNativeQuery(
            "DELETE FROM import_split_windows WHERE job_id IN (" + markers(jobIds) + ")");
    bindMarkers(query, jobIds);
    query.executeUpdate();
  }

  /** 删除这批任务的产物。 */
  public void deleteArtifacts(List<UUID> jobIds) {
    if (jobIds.isEmpty()) return;
    Query query =
        em.createNativeQuery(
            "DELETE FROM processing_artifacts WHERE import_job_id IN (" + markers(jobIds) + ")");
    bindMarkers(query, jobIds);
    query.executeUpdate();
  }

  /** 锁住 File 行；不存在返回 false。 */
  public boolean lockFile(UUID fileId) {
    Query query = em.createNativeQuery("SELECT id FROM files WHERE id = :id FOR UPDATE");
    query.setParameter("id", fileId);
    return !query.getResultList().isEmpty();
  }

  /** 该文件是否仍被产物或试卷引用。 */
  public boolean isFileReferenced(UUID fileId) {
    Query artifacts =
        em.createNativeQuery("SELECT id FROM processing_artifacts WHERE file_id = :id LIMIT 1");
    artifacts.setParameter("id", fileId);
    if (!artifacts.getResultList().isEmpty()) return true;
    Query papers =
        em.createNativeQuery("SELECT id FROM papers WHERE standard_file_id = :id LIMIT 1");
    papers.setParameter("id", fileId);
    return !papers.getResultList().isEmpty();
  }

  /** 删除文件行。 */
  public void deleteFile(UUID fileId) {
    Query query = em.createNativeQuery("DELETE FROM files WHERE id = :id");
    query.setParameter("id", fileId);
    query.executeUpdate();
  }

  /** 该批次是否已无任务；是则删掉批次行。 */
  public void deleteEmptyBatch(UUID batchId) {
    if (batchId == null) return;
    Query remaining =
        em.createNativeQuery("SELECT id FROM import_jobs WHERE batch_id = :id LIMIT 1");
    remaining.setParameter("id", batchId);
    if (!remaining.getResultList().isEmpty()) return;
    Query drop = em.createNativeQuery("DELETE FROM import_batches WHERE id = :id");
    drop.setParameter("id", batchId);
    drop.executeUpdate();
  }

  /** 把任务标记为结果已删除并清空阶段状态。 */
  public void markResultDeleted(UUID jobId) {
    Query query =
        em.createNativeQuery(
            "UPDATE import_jobs SET status = CAST(:status AS import_job_status_enum),"
                + " stage_inputs = '{}'::jsonb, stage_states = '{}'::jsonb,"
                + " stage_outputs = '{}'::jsonb, error_code = NULL, error_detail = NULL,"
                + " celery_task_id = NULL WHERE id = :id");
    query.setParameter("status", RESULT_DELETED);
    query.setParameter("id", jobId);
    query.executeUpdate();
  }

  /** 删除任务行。 */
  public void deleteJob(UUID jobId) {
    Query query = em.createNativeQuery("DELETE FROM import_jobs WHERE id = :id");
    query.setParameter("id", jobId);
    query.executeUpdate();
  }

  /** 删除试卷行。 */
  public void deletePaper(UUID paperId) {
    Query query = em.createNativeQuery("DELETE FROM papers WHERE id = :id");
    query.setParameter("id", paperId);
    query.executeUpdate();
  }

  /** 追加一条试卷/导入删除审计。 */
  public void appendDeletionAudit(
      String entityType,
      UUID entityId,
      String action,
      UUID actorId,
      String actorRole,
      UUID paperId,
      UUID importJobId,
      String evidenceJson) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO audit_events (id, entity_type, entity_id, action, actor_user_id,"
                + " actor_role, paper_id, import_job_id, evidence) VALUES (gen_random_uuid(),"
                + " :entityType, :entityId, :action, :actorId, :actorRole, :paperId, :importJobId,"
                + " CAST(:evidence AS jsonb))");
    query.setParameter("entityType", entityType);
    query.setParameter("entityId", entityId);
    query.setParameter("action", action);
    query.setParameter("actorId", actorId);
    query.setParameter("actorRole", actorRole);
    query.setParameter("paperId", paperId);
    query.setParameter("importJobId", importJobId);
    query.setParameter("evidence", evidenceJson);
    query.executeUpdate();
  }

  /** 逐项参数标记：与仓库其它原生查询一致，不用 {@code IN (:collection)}。 */
  private static String markers(List<UUID> ids) {
    StringBuilder output = new StringBuilder();
    for (int index = 0; index < ids.size(); index++) {
      if (index > 0) output.append(',');
      output.append(":job").append(index);
    }
    return output.toString();
  }

  /** 按标记顺序绑定 id 列表。 */
  private static void bindMarkers(Query query, List<UUID> ids) {
    for (int index = 0; index < ids.size(); index++)
      query.setParameter("job" + index, ids.get(index));
  }

  private static Set<UUID> collect(Query query) {
    Set<UUID> ids = new LinkedHashSet<>();
    for (Object row : query.getResultList()) ids.add((UUID) row);
    return ids;
  }
}
