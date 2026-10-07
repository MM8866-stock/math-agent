/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/SimilarityQueries.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/**
 * 相似题向量查询，对照 Python {@code app/services/questions/queries.py} 的 {@code similar_questions}。
 *
 * <p>只读：绑定与向量都不在本类修改；查询限定生效绑定的 {@code embedding_version}，排除自身并按 {@code distance,id} 排序。
 */
@Repository
public class SimilarityQueries {
  /** 生效嵌入绑定：只暴露查询需要的三个字段。 */
  public record Binding(UUID id, String embeddingVersion, String namespaceState) {}

  /** 相似题行：正式题摘要字段 + 余弦距离。 */
  public record Row(
      UUID id,
      Long questionNumber,
      String questionType,
      String stemText,
      String qualityStatus,
      String subject,
      String stage,
      String grade,
      Integer difficultyScore,
      String difficultyLabel,
      Integer version,
      OffsetDateTime createdAt,
      OffsetDateTime updatedAt,
      String optionsJson,
      double distance) {}

  private final EntityManager em;

  /** 注入 JPA EntityManager。 */
  public SimilarityQueries(EntityManager em) {
    this.em = em;
  }

  /** 当前生效的嵌入绑定；没有生效行时返回 null。 */
  public Binding activeBinding() {
    Query query =
        em.createNativeQuery(
            "SELECT b.id, b.embedding_version, b.embedding_namespace_state FROM model_bindings b"
                + " WHERE b.purpose = 'question_embedding' AND b.status::text = 'active'"
                + " LIMIT 1");
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    return new Binding((UUID) row[0], (String) row[1], (String) row[2]);
  }

  /** 源题在给定版本下是否存在向量行。 */
  public boolean hasEmbedding(UUID questionId, String embeddingVersion) {
    Query query =
        em.createNativeQuery(
            "SELECT 1 FROM question_embeddings e WHERE e.question_id = :questionId"
                + " AND e.embedding_version = :version");
    query.setParameter("questionId", questionId);
    query.setParameter("version", embeddingVersion);
    return !query.getResultList().isEmpty();
  }

  /**
   * 同一版本内的近邻：距离由数据库计算，Java 不搬运向量本身。
   *
   * <p>与 Python 一致：排除源题自身、限定生效版本、按距离与 id 排序并限制条数。
   */
  public List<Row> similar(UUID sourceId, String embeddingVersion, int limit) {
    Query query =
        em.createNativeQuery(
            "SELECT q.id, q.question_number, q.question_type::text, q.stem_text,"
                + " q.quality_status::text, q.subject, q.stage, q.grade, q.difficulty_score,"
                + " q.difficulty_label, q.version, q.created_at, q.updated_at,"
                + " q.options_json::text,"
                + " (e.embedding <=> (SELECT s.embedding FROM question_embeddings s"
                + " WHERE s.question_id = :sourceId AND s.embedding_version = :version))::float8"
                + " AS distance"
                + " FROM questions q JOIN question_embeddings e ON e.question_id = q.id"
                + " WHERE q.id <> :sourceId AND e.embedding_version = :version"
                + " ORDER BY distance, q.id LIMIT :limit");
    query.setParameter("sourceId", sourceId);
    query.setParameter("version", embeddingVersion);
    query.setParameter("limit", limit);
    List<Row> rows = new ArrayList<>();
    for (Object raw : query.getResultList()) {
      Object[] row = (Object[]) raw;
      rows.add(
          new Row(
              (UUID) row[0],
              row[1] == null ? null : ((Number) row[1]).longValue(),
              (String) row[2],
              (String) row[3],
              (String) row[4],
              (String) row[5],
              (String) row[6],
              (String) row[7],
              row[8] == null ? null : ((Number) row[8]).intValue(),
              (String) row[9],
              row[10] == null ? null : ((Number) row[10]).intValue(),
              JdbcValues.timestamp(row[11]),
              JdbcValues.timestamp(row[12]),
              (String) row[13],
              ((Number) row[14]).doubleValue()));
    }
    return rows;
  }
}
