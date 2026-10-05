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
}
