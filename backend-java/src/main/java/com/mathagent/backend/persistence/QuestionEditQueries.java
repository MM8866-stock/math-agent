/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/QuestionEditQueries.java）。
 */
package com.mathagent.backend.persistence;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/**
 * 题目编辑的写路径 SQL，对照 Python {@code app/services/questions/editing.py} 与 {@code figure_references.py}。
 *
 * <p>行锁与 UPDATE 用原生标量语句：{@link QuestionEntity} 是只读投影（{@code @Immutable}），不承担写入。行锁快照按列读成
 * 标量，这样后续重新读取响应投影时不会命中一级缓存里的旧实体。只在至少一列变化时才发 UPDATE —— 与 SQLAlchemy 只在脏字段存在时才发 UPDATE 的行为一致，因此 no-op
 * 不递增 version。
 */
@Repository
public class QuestionEditQueries {
  private static final ObjectMapper JSON = new ObjectMapper();

  /** 题目向量用途控制的 purpose 值。 */
  public static final String EMBEDDING_PURPOSE = "question_embedding";

  /** 行锁下的当前题目字段快照，用于差量计算。 */
  public record Locked(
      int version,
      String questionType,
      String stemText,
      JsonNode optionsJson,
      String answerText,
      String solutionText,
      JsonNode formulas,
      JsonNode figures,
      String contentFingerprint,
      String subject,
      String stage,
      String grade,
      JsonNode knowledgePoints,
      Integer difficultyScore,
      String difficultyLabel,
      UUID updatedBy) {}

  /** 可编辑列；顺序即 UPDATE 语句里的赋值顺序。 */
  private static final List<String> COLUMNS =
      List.of(
          "question_type",
          "stem_text",
          "options_json",
          "answer_text",
          "solution_text",
          "formulas",
          "figures",
          "subject",
          "stage",
          "grade",
          "knowledge_points",
          "difficulty_score",
          "difficulty_label",
          "content_fingerprint");

  /** JSONB 列，写库前转成文本再 CAST。 */
  private static final Set<String> JSON_COLUMNS =
      Set.of("options_json", "formulas", "figures", "knowledge_points");

  private final EntityManager em;

  /** 注入 JPA EntityManager；所有语句都在调用方事务内执行。 */
  public QuestionEditQueries(EntityManager em) {
    this.em = em;
  }

  /**
   * 锁住题目向量用途控制行。
   *
   * <p>返回 false 表示控制行缺失，调用方按 Python 的 {@code CONFIG_UNAVAILABLE} 处理。这条锁必须先于题目行锁， 与发布/刷新共用同一把锁， 不能由
   * Java 单方面改变顺序。
   */
  public boolean lockPurpose() {
    Query query =
        em.createNativeQuery(
            "SELECT purpose FROM model_purpose_controls WHERE purpose = :purpose FOR UPDATE");
    query.setParameter("purpose", EMBEDDING_PURPOSE);
    return !query.getResultList().isEmpty();
  }

  /** 锁住题目行并返回字段快照；不存在时返回 null。 */
  public Locked lockRow(UUID questionId) {
    Query query =
        em.createNativeQuery(
            "SELECT version, question_type::text, stem_text, options_json::text, answer_text,"
                + " solution_text, formulas::text, figures::text, content_fingerprint, subject,"
                + " stage, grade, knowledge_points::text, difficulty_score, difficulty_label,"
                + " updated_by FROM questions WHERE id = :questionId FOR UPDATE");
    query.setParameter("questionId", questionId);
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    return new Locked(
        ((Number) row[0]).intValue(),
        (String) row[1],
        (String) row[2],
        parse((String) row[3]),
        (String) row[4],
        (String) row[5],
        parse((String) row[6]),
        parse((String) row[7]),
        (String) row[8],
        (String) row[9],
        (String) row[10],
        (String) row[11],
        parse((String) row[12]),
        row[13] == null ? null : ((Number) row[13]).intValue(),
        (String) row[14],
        (UUID) row[15]);
  }

  /**
   * 只更新发生变化的列，并递增 version 与刷新 updated_at；values 为空时不发语句。
   *
   * <p>{@code updatedBy} 只在它相对行锁快照真的变化时才传入（否则传 null）。Python 的 {@code update_question} 无条件赋 {@code
   * question.updated_by}，SQLAlchemy 只在该值变化时才算脏字段，因此「没有请求字段变化但仍写了 updated_by」同样会递增版本， 而 updated_by
   * 本身不进审计 changes。
   *
   * <p>JSONB 列的值必须是 {@link JsonNode}；调用方负责转换，这里只做文本 CAST。
   */
  public void applyUpdate(UUID questionId, Map<String, Object> values, UUID updatedBy) {
    if (values.isEmpty() && updatedBy == null) return;
    List<String> assignments = new ArrayList<>();
    Map<String, Object> params = new LinkedHashMap<>();
    for (String column : COLUMNS) {
      if (!values.containsKey(column)) continue;
      Object value = values.get(column);
      if (JSON_COLUMNS.contains(column)) {
        assignments.add(column + " = CAST(:" + column + " AS jsonb)");
        params.put(column, value == null ? null : value.toString());
      } else if ("question_type".equals(column)) {
        assignments.add(column + " = CAST(:" + column + " AS question_type_enum)");
        params.put(column, value);
      } else {
        assignments.add(column + " = :" + column);
        params.put(column, value);
      }
    }
    if (updatedBy != null) {
      assignments.add("updated_by = :updatedBy");
      params.put("updatedBy", updatedBy);
    }
    assignments.add("updated_at = now()");
    assignments.add("version = version + 1");
    Query query =
        em.createNativeQuery(
            "UPDATE questions SET " + String.join(", ", assignments) + " WHERE id = :questionId");
    params.forEach(query::setParameter);
    query.setParameter("questionId", questionId);
    query.executeUpdate();
  }

  /** 内容字段变化时删除该题的全部旧向量行，对照 Python 的 delete(QuestionEmbedding)。 */
  public void deleteEmbeddings(UUID questionId) {
    Query query =
        em.createNativeQuery("DELETE FROM question_embeddings WHERE question_id = :questionId");
    query.setParameter("questionId", questionId);
    query.executeUpdate();
  }

  /** 配图引用整体替换：先删旧行再按位置写入新行，对照 Python 的 replace_question_figure_references。 */
  public void replaceFigures(UUID questionId, List<Map<String, Object>> figures) {
    Query delete =
        em.createNativeQuery(
            "DELETE FROM question_figure_references WHERE question_id = :questionId");
    delete.setParameter("questionId", questionId);
    delete.executeUpdate();
    if (figures == null) return;
    for (int position = 0; position < figures.size(); position++) {
      Map<String, Object> figure = figures.get(position);
      Query insert =
          em.createNativeQuery(
              "INSERT INTO question_figure_references (question_id, position, artifact_id, path,"
                  + " role) VALUES (:questionId, :position, :artifactId, :path, :role)");
      insert.setParameter("questionId", questionId);
      insert.setParameter("position", position);
      insert.setParameter("artifactId", UUID.fromString((String) figure.get("artifact_id")));
      insert.setParameter("path", figure.get("path"));
      insert.setParameter("role", figure.get("role"));
      insert.executeUpdate();
    }
  }

  /**
   * 校验配图产物：锁住命中的产物行并返回允许的产物 ID 集合。
   *
   * <p>对照 Python {@code validate_question_figures} 的 {@code
   * with_for_update(of=ProcessingArtifact)}： 锁的是 processing_artifacts，不是 files。
   */
  public Set<UUID> allowedArtifacts(Set<UUID> artifactIds) {
    if (artifactIds.isEmpty()) return Set.of();
    List<String> markers = new ArrayList<>();
    for (int index = 0; index < artifactIds.size(); index++) markers.add(":artifact" + index);
    Query query =
        em.createNativeQuery(
            "SELECT pa.id, pa.artifact_type, f.mime_type, pa.metadata::text,"
                + " pa.import_job_id FROM processing_artifacts pa JOIN files f ON f.id = pa.file_id"
                + " WHERE pa.id IN ("
                + String.join(",", markers)
                + ") FOR UPDATE OF pa");
    int index = 0;
    for (UUID artifactId : artifactIds) query.setParameter("artifact" + index++, artifactId);
    Set<UUID> allowed = new LinkedHashSet<>();
    for (Object raw : query.getResultList()) {
      Object[] row = (Object[]) raw;
      if (com.mathagent.backend.domain.QuestionFigures.artifactAllowed(
          (String) row[1], (String) row[2], parse((String) row[3]), (UUID) row[4], null)) {
        allowed.add((UUID) row[0]);
      }
    }
    return allowed;
  }

  /** 追加一条题目审计事件；changes 为 null 时写 SQL NULL，与 Python 的 {@code changes or None} 一致。 */
  public void appendAudit(UUID questionId, UUID actorUserId, String actorRole, String changesJson) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO audit_events (id, entity_type, entity_id, question_id, action,"
                + " actor_user_id, actor_role, changes) VALUES (gen_random_uuid(), 'question',"
                + " :questionId, :questionId, 'question.updated', :actorUserId, :actorRole,"
                + " CAST(:changes AS jsonb))");
    query.setParameter("questionId", questionId);
    query.setParameter("actorUserId", actorUserId);
    query.setParameter("actorRole", actorRole);
    query.setParameter("changes", changesJson);
    query.executeUpdate();
  }

  /** 该题引用到的试卷 id，按 id 升序；用于删除前告知影响范围。 */
  public List<UUID> detachedPaperIds(UUID questionId) {
    Query query =
        em.createNativeQuery(
            "SELECT paper_id FROM paper_questions WHERE question_id = :id ORDER BY paper_id");
    query.setParameter("id", questionId);
    List<UUID> ids = new ArrayList<>();
    for (Object row : query.getResultList()) ids.add((UUID) row);
    return ids;
  }

  /** 解除指向该题的重复候选：把题目 id 记进证据后置空，保留候选本身。 */
  public void clearDuplicateReferences(UUID questionId) {
    Query query =
        em.createNativeQuery(
            "UPDATE question_candidates SET duplicate_of_question_id = NULL,"
                + " duplicate_evidence = coalesce(duplicate_evidence, '{}'::jsonb)"
                + " || jsonb_build_object('deleted_question_id', CAST(:questionId AS text))"
                + " WHERE duplicate_of_question_id = :questionId");
    query.setParameter("questionId", questionId);
    query.executeUpdate();
  }

  /** 先解除试卷引用（question_id 外键是 RESTRICT），再删题目本体。 */
  public void deleteQuestion(UUID questionId) {
    Query unlink =
        em.createNativeQuery("DELETE FROM paper_questions WHERE question_id = :questionId");
    unlink.setParameter("questionId", questionId);
    unlink.executeUpdate();
    Query drop = em.createNativeQuery("DELETE FROM questions WHERE id = :questionId");
    drop.setParameter("questionId", questionId);
    drop.executeUpdate();
  }

  /** 追加一条题目删除审计，evidence 由调用方给出。 */
  public void appendDeletionAudit(
      UUID questionId, UUID actorUserId, String actorRole, String evidenceJson) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO audit_events (id, entity_type, entity_id, action, actor_user_id,"
                + " actor_role, evidence, question_id) VALUES (gen_random_uuid(), 'question',"
                + " :questionId, 'question.deleted', :actorUserId, :actorRole,"
                + " CAST(:evidence AS jsonb), :questionId)");
    query.setParameter("questionId", questionId);
    query.setParameter("actorUserId", actorUserId);
    query.setParameter("actorRole", actorRole);
    query.setParameter("evidence", evidenceJson);
    query.executeUpdate();
  }

  /** 宽松解析 JSONB 文本；SQL NULL 与非法 JSON 都按 null 处理。 */
  private static JsonNode parse(String value) {
    if (value == null) return null;
    try {
      return JSON.readTree(value);
    } catch (JsonProcessingException error) {
      return null;
    }
  }
}
