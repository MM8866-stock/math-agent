/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/AssetQueries.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.util.List;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/**
 * 资产读取入口的只读取数，对照 Python {@code app/api/papers.py} 等处的「先取试卷、再取文件行」两步链。
 *
 * <p>两步必须分开：试卷不存在与「试卷存在但没有标准文件」在 Python 里是两条不同消息的 404，合并成一次连接查询就分不出来了。
 */
@Repository
public class AssetQueries {
  /** {@code files} 行里响应需要的列；磁盘路径只从 {@code storage_key} 解析。 */
  public record FileRow(
      UUID id,
      String storageKey,
      String originalFilename,
      String mimeType,
      long sizeBytes,
      String sha256,
      String fileType) {}

  /** 试卷的标准文件指针；试卷本身不存在时返回 null。 */
  public record PaperFile(UUID paperId, UUID standardFileId) {}

  /** 导入任务的读取投影：审核者判定需要的批次创建者与裁剪清单都在这里。 */
  public record JobRow(
      UUID id, String jobType, UUID batchId, String batchCreatedBy, String regionsJson) {}

  /** 处理产物的读取投影；{@code metadataJson} 保留原始文本供调用方按需解析。 */
  public record ArtifactRow(
      UUID id, UUID fileId, String artifactType, String checksum, String metadataJson) {}

  private static final String FILE_COLUMNS =
      "id, storage_key, original_filename, mime_type, size_bytes, sha256, file_type";

  private final EntityManager em;

  /** 注入 JPA EntityManager；所有语句都在调用方事务内执行。 */
  public AssetQueries(EntityManager em) {
    this.em = em;
  }

  /** 读试卷的标准文件指针；试卷不存在返回 null，未关联标准文件时 {@code standardFileId} 为 null。 */
  public PaperFile paperFile(UUID paperId) {
    Query query =
        em.createNativeQuery("SELECT id, standard_file_id FROM papers WHERE id = :paperId");
    query.setParameter("paperId", paperId);
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    return new PaperFile((UUID) row[0], (UUID) row[1]);
  }

  /** 按 id 读文件行；不存在返回 null。 */
  public FileRow file(UUID fileId) {
    Query query = em.createNativeQuery("SELECT " + FILE_COLUMNS + " FROM files WHERE id = :fileId");
    query.setParameter("fileId", fileId);
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    return new FileRow(
        (UUID) row[0],
        (String) row[1],
        (String) row[2],
        (String) row[3],
        ((Number) row[4]).longValue(),
        (String) row[5],
        (String) row[6]);
  }

  /** 按 id 读导入任务；不存在返回 null。裁剪清单是 {@code stage_outputs} 里的 JSON。 */
  public JobRow importJob(UUID jobId) {
    Query query =
        em.createNativeQuery(
            "SELECT j.id, j.job_type::text, j.batch_id, b.created_by::text,"
                + " CAST(j.stage_outputs->'regions' AS text) FROM import_jobs j"
                + " LEFT JOIN import_batches b ON b.id = j.batch_id WHERE j.id = :jobId");
    query.setParameter("jobId", jobId);
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    return new JobRow(
        (UUID) row[0], (String) row[1], (UUID) row[2], (String) row[3], (String) row[4]);
  }

  /** 候选的来源材料指针：读取材料前要先按 question_key + bundle_hash 定位材料包。 */
  public record CandidateEvidence(UUID importJobId, String questionKey, String bundleHash) {}

  /** 读候选的来源材料指针；候选不存在或证据缺字段都返回 null。 */
  public CandidateEvidence candidateEvidence(UUID candidateId) {
    Query query =
        em.createNativeQuery(
            "SELECT import_job_id, split_evidence->>'question_key',"
                + " split_evidence->>'bundle_hash' FROM question_candidates WHERE id = :id");
    query.setParameter("id", candidateId);
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    if (row[1] == null || row[2] == null) return null;
    return new CandidateEvidence((UUID) row[0], (String) row[1], (String) row[2]);
  }

  /** 题目是否真的关联了该产物；未关联时 Python 直接按未找到处理。 */
  public boolean figureReference(UUID questionId, UUID artifactId) {
    Query query =
        em.createNativeQuery(
            "SELECT 1 FROM question_figure_references WHERE question_id = :questionId"
                + " AND artifact_id = :artifactId");
    query.setParameter("questionId", questionId);
    query.setParameter("artifactId", artifactId);
    return !query.getResultList().isEmpty();
  }

  /** 按 id 读处理产物；不存在返回 null。 */
  public ArtifactRow artifact(UUID artifactId) {
    Query query =
        em.createNativeQuery(
            "SELECT id, file_id, artifact_type, checksum, metadata::text FROM processing_artifacts"
                + " WHERE id = :artifactId");
    query.setParameter("artifactId", artifactId);
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    return new ArtifactRow(
        (UUID) row[0], (UUID) row[1], (String) row[2], (String) row[3], (String) row[4]);
  }

  /**
   * 候选配图：一次查询同时完成可审核任务判定、figures 包含判定与产物归属判定。
   *
   * <p>对照 Python {@code _current_candidate} + {@code read_candidate_figure} 的链条。可审核任务等于 {@code
   * reviewable_job_clause()}：要么是试卷的当前正式结果，要么是该试卷最新一份「待审且尚未替换正式关联」的 MinerU/ZJW 结果（用窗口函数取每张试卷最新一条，对应
   * SQLAlchemy 的 {@code distinct(paper_id)}）。
   */
  public ArtifactRow candidateFigureArtifact(UUID candidateId, UUID artifactId) {
    String sql =
        "WITH pending AS ("
            + " SELECT i.id, row_number() OVER (PARTITION BY i.paper_id ORDER BY i.created_at DESC,"
            + " i.id DESC) AS rank FROM import_jobs i"
            + " WHERE i.stage_inputs->>'pipeline_version' IN ('mineru-region-v1','zjw-question-llm-v1')"
            + " AND i.status::text IN ('running','succeeded')"
            + " AND (i.stage_states->'routing'->>'status' IN ('awaiting_human_review','succeeded')"
            + " OR i.stage_states->'extracting_questions'->>'status' = 'succeeded')"
            + " AND (i.stage_inputs->>'pipeline_version' = 'zjw-question-llm-v1'"
            + " OR i.stage_outputs->'question_review'->>'status' IS NULL"
            + " OR i.stage_outputs->'question_review'->>'status' IN ('awaiting','pending','')))"
            + " SELECT pa.id, pa.file_id, pa.artifact_type, pa.checksum, pa.metadata::text"
            + " FROM question_candidates c"
            + " JOIN import_jobs j ON j.id = c.import_job_id"
            + " JOIN papers p ON p.id = j.paper_id"
            + " JOIN processing_artifacts pa ON pa.import_job_id = c.import_job_id"
            + " AND pa.id = :artifactId"
            + " LEFT JOIN pending ON pending.id = j.id AND pending.rank = 1"
            + " WHERE c.id = :candidateId AND c.figures @> CAST(:figure AS jsonb)"
            + " AND (p.current_result_job_id = j.id OR pending.id IS NOT NULL)";
    Query query = em.createNativeQuery(sql);
    query.setParameter("candidateId", candidateId);
    query.setParameter("artifactId", artifactId);
    query.setParameter("figure", "[{\"artifact_id\":\"" + artifactId + "\"}]");
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    return new ArtifactRow(
        (UUID) row[0], (UUID) row[1], (String) row[2], (String) row[3], (String) row[4]);
  }
}
