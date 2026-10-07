/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/CandidateReviewQueries.java）。
 */
package com.mathagent.backend.persistence;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/**
 * 候选题写路径的 SQL，对照 Python {@code app/services/questions/review.py} 与 {@code publishing.py}。
 *
 * <p>行锁与 UPDATE 用原生语句：{@link QuestionCandidateEntity} 是只读投影，不承担写入。 只在脏列上发 UPDATE，与 SQLAlchemy
 * 的脏字段语义一致。
 */
@Repository
public class CandidateReviewQueries {
  private static final ObjectMapper JSON = new ObjectMapper();

  /** 可编辑列，与 Python {@code CandidatePatch} 的字段集合一致；名称同时就是列名。 */
  public static final List<String> EDITABLE =
      List.of(
          "question_type",
          "stem_text",
          "options_json",
          "answer_text",
          "solution_text",
          "formulas",
          "figures",
          "content_fingerprint",
          "embedding_status");

  /** JSONB 列，写库前转成文本再 CAST。 */
  private static final Set<String> JSON_COLUMNS = Set.of("options_json", "formulas", "figures");

  /** 锁住候选行并返回其版本；不存在时返回 null。 */
  public Integer lockCandidate(UUID candidateId) {
    Query query =
        em.createNativeQuery("SELECT version FROM question_candidates WHERE id = :id FOR UPDATE");
    query.setParameter("id", candidateId);
    List<?> rows = query.getResultList();
    return rows.isEmpty() ? null : ((Number) rows.get(0)).intValue();
  }

  /** 按脏列更新候选并递增版本与刷新 updated_at；values 为空时不发语句。 */
  public void applyUpdate(UUID candidateId, Map<String, Object> values) {
    if (values.isEmpty()) return;
    List<String> assignments = new ArrayList<>();
    Map<String, Object> params = new LinkedHashMap<>();
    for (String column : EDITABLE) {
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
    assignments.add("updated_at = now()");
    assignments.add("version = version + 1");
    Query query =
        em.createNativeQuery(
            "UPDATE question_candidates SET " + String.join(", ", assignments) + " WHERE id = :id");
    params.forEach(query::setParameter);
    query.setParameter("id", candidateId);
    query.executeUpdate();
  }

  /** 把候选标记为已审核的某个终态（批准/驳回/判重）并记录审核人与时间。 */
  public void markReviewed(
      UUID candidateId, String status, UUID reviewerId, UUID duplicateOfQuestionId) {
    Query query =
        em.createNativeQuery(
            "UPDATE question_candidates SET status = CAST(:status AS question_candidate_status_enum),"
                + " reviewed_by = :reviewer, reviewed_at = now(),"
                + " duplicate_of_question_id = :duplicateOf,"
                + " duplicate_evidence = CASE WHEN :linkEvidence THEN CAST('{\"review_link\": true}'"
                + " AS jsonb) ELSE duplicate_evidence END"
                + " WHERE id = :id");
    query.setParameter("status", status);
    query.setParameter("reviewer", reviewerId);
    query.setParameter("duplicateOf", duplicateOfQuestionId);
    query.setParameter("linkEvidence", duplicateOfQuestionId != null);
    query.setParameter("id", candidateId);
    query.executeUpdate();
  }

  /** 删除该候选的全部向量行，对照 Python 的 delete(QuestionEmbedding)。 */
  public void deleteEmbeddings(UUID candidateId) {
    Query query = em.createNativeQuery("DELETE FROM question_embeddings WHERE candidate_id = :id");
    query.setParameter("id", candidateId);
    query.executeUpdate();
  }

  /** 候选已关联的正式题 id（经 paper_questions 反查），没有时返回 null。 */
  public UUID linkedQuestionId(UUID candidateId) {
    Query query =
        em.createNativeQuery(
            "SELECT question_id FROM paper_questions WHERE candidate_id = :id LIMIT 1");
    query.setParameter("id", candidateId);
    List<?> rows = query.getResultList();
    return rows.isEmpty() ? null : (UUID) rows.get(0);
  }

  /** 正式题的版本，用于批准已关联暂定题时的乐观锁校验。 */
  public Integer questionVersion(UUID questionId) {
    Query query = em.createNativeQuery("SELECT version FROM questions WHERE id = :id");
    query.setParameter("id", questionId);
    List<?> rows = query.getResultList();
    return rows.isEmpty() ? null : ((Number) rows.get(0)).intValue();
  }

  /** 正式题的内容指纹，用于判断候选内容是否已与正式题分叉。 */
  public String questionFingerprint(UUID questionId) {
    Query query = em.createNativeQuery("SELECT content_fingerprint FROM questions WHERE id = :id");
    query.setParameter("id", questionId);
    List<?> rows = query.getResultList();
    return rows.isEmpty() ? null : (String) rows.get(0);
  }

  /** 追加一条审核审计事件；changes/evidence/reason 为空时写 SQL NULL。 */
  public void appendAudit(
      UUID candidateId,
      UUID importJobId,
      UUID actorUserId,
      String actorRole,
      String action,
      String changesJson,
      String evidenceJson,
      String reason,
      UUID questionId,
      UUID paperId) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO audit_events (id, entity_type, entity_id, action, actor_user_id,"
                + " actor_role, changes, evidence, reason, candidate_id, import_job_id,"
                + " question_id, paper_id) VALUES (gen_random_uuid(), 'question_candidate', :id,"
                + " :action, :actorUserId, :actorRole, CAST(:changes AS jsonb),"
                + " CAST(:evidence AS jsonb), :reason, :id, :importJobId, :questionId, :paperId)");
    query.setParameter("id", candidateId);
    query.setParameter("action", action);
    query.setParameter("actorUserId", actorUserId);
    query.setParameter("actorRole", actorRole);
    query.setParameter("changes", changesJson);
    query.setParameter("evidence", evidenceJson);
    query.setParameter("reason", reason);
    query.setParameter("importJobId", importJobId);
    query.setParameter("questionId", questionId);
    query.setParameter("paperId", paperId);
    query.executeUpdate();
  }

  /** 锁住候选已关联的正式题并返回其 id；没有关联时返回 null。 */
  public UUID lockLinkedQuestion(UUID candidateId) {
    Query query =
        em.createNativeQuery(
            "SELECT pq.question_id FROM paper_questions pq WHERE pq.candidate_id = :id"
                + " FOR UPDATE OF pq");
    query.setParameter("id", candidateId);
    List<?> rows = query.getResultList();
    return rows.isEmpty() ? null : (UUID) rows.get(0);
  }

  /** 正式题的质量状态。 */
  public String questionQualityStatus(UUID questionId) {
    Query query = em.createNativeQuery("SELECT quality_status::text FROM questions WHERE id = :id");
    query.setParameter("id", questionId);
    List<?> rows = query.getResultList();
    return rows.isEmpty() ? null : (String) rows.get(0);
  }

  /** 删除候选行（批量 delete 用）。 */
  public void deleteCandidate(UUID candidateId) {
    Query query = em.createNativeQuery("DELETE FROM question_candidates WHERE id = :id");
    query.setParameter("id", candidateId);
    query.executeUpdate();
  }

  /** 该试卷与来源序号上已有的关联行：返回 [relation_id, candidate_id]。 */
  public List<Object[]> relationAt(UUID paperId, int sourceOrder) {
    Query query =
        em.createNativeQuery(
            "SELECT id, candidate_id FROM paper_questions WHERE paper_id = :paperId"
                + " AND source_order = :sourceOrder FOR UPDATE");
    query.setParameter("paperId", paperId);
    query.setParameter("sourceOrder", sourceOrder);
    List<Object[]> rows = new ArrayList<>();
    for (Object raw : query.getResultList()) rows.add((Object[]) raw);
    return rows;
  }

  /** 复用已有关系行：改指到本次发布的正式题并打上审核关联证据。 */
  public void updateRelation(
      UUID relationId, UUID questionId, UUID candidateId, String evidenceJson) {
    Query query =
        em.createNativeQuery(
            "UPDATE paper_questions SET question_id = :questionId, candidate_id = :candidateId,"
                + " source_evidence = CAST(:evidence AS jsonb) WHERE id = :id");
    query.setParameter("questionId", questionId);
    query.setParameter("candidateId", candidateId);
    query.setParameter("evidence", evidenceJson);
    query.setParameter("id", relationId);
    query.executeUpdate();
  }

  /** 任务所属试卷 id。 */
  public UUID jobPaperId(UUID jobId) {
    Query query = em.createNativeQuery("SELECT paper_id FROM import_jobs WHERE id = :id");
    query.setParameter("id", jobId);
    List<?> rows = query.getResultList();
    return rows.isEmpty() ? null : (UUID) rows.get(0);
  }

  /** 最新一条候选向量的版本；没有向量时返回 null（批准后需要重新生成）。 */
  public String latestEmbeddingVersion(UUID candidateId) {
    Query query =
        em.createNativeQuery(
            "SELECT embedding_version FROM question_embeddings WHERE candidate_id = :id"
                + " ORDER BY created_at DESC LIMIT 1");
    query.setParameter("id", candidateId);
    List<?> rows = query.getResultList();
    return rows.isEmpty() ? null : (String) rows.get(0);
  }

  /** 按候选内容插入正式题并返回新题 id，对照 Python publish_candidate 的 Question(...)。 */
  public UUID insertQuestion(
      String questionType,
      String stemText,
      String optionsJson,
      String answerText,
      String solutionText,
      String formulasJson,
      String figuresJson,
      String fingerprint,
      String qualityStatus,
      UUID jobId) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO questions (id, question_type, stem_text, options_json, answer_text,"
                + " solution_text, formulas, figures, content_fingerprint, quality_status,"
                + " created_by_job_id) VALUES (gen_random_uuid(),"
                + " CAST(:questionType AS question_type_enum), :stemText,"
                + " CAST(:optionsJson AS jsonb), :answerText, :solutionText,"
                + " CAST(:formulasJson AS jsonb), CAST(:figuresJson AS jsonb), :fingerprint,"
                + " CAST(:qualityStatus AS question_quality_status_enum), :jobId) RETURNING id");
    query.setParameter("questionType", questionType);
    query.setParameter("stemText", stemText);
    query.setParameter("optionsJson", optionsJson);
    query.setParameter("answerText", answerText);
    query.setParameter("solutionText", solutionText);
    query.setParameter("formulasJson", formulasJson);
    query.setParameter("figuresJson", figuresJson);
    query.setParameter("fingerprint", fingerprint);
    query.setParameter("qualityStatus", qualityStatus);
    query.setParameter("jobId", jobId);
    return (UUID) query.getSingleResult();
  }

  /** 把候选向量复制到正式题名下，对照 Python {@code _copy_embedding}。 */
  public void copyEmbedding(UUID candidateId, UUID questionId) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO question_embeddings (id, question_id, candidate_id, embedding_model,"
                + " embedding_dimension, output_dtype, embedding_version, content_hash, embedding)"
                + " SELECT gen_random_uuid(), :questionId, NULL, embedding_model,"
                + " embedding_dimension, output_dtype, embedding_version, content_hash, embedding"
                + " FROM question_embeddings WHERE candidate_id = :candidateId");
    query.setParameter("questionId", questionId);
    query.setParameter("candidateId", candidateId);
    query.executeUpdate();
  }

  /** 建立试卷与正式题的关联，对照 Python {@code _paper_question}。 */
  public void insertRelation(
      UUID paperId,
      UUID questionId,
      UUID candidateId,
      int sourceOrder,
      String questionNo,
      String pageRange,
      String markdownSpan,
      String blockIds,
      String evidenceJson,
      UUID jobId) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO paper_questions (id, paper_id, question_id, candidate_id, source_order,"
                + " question_no, page_range, markdown_span, block_ids, source_evidence,"
                + " linked_by_job_id) VALUES (gen_random_uuid(), :paperId, :questionId,"
                + " :candidateId, :sourceOrder, :questionNo, CAST(:pageRange AS jsonb),"
                + " CAST(:markdownSpan AS jsonb), CAST(:blockIds AS jsonb),"
                + " CAST(:evidence AS jsonb), :jobId)");
    query.setParameter("paperId", paperId);
    query.setParameter("questionId", questionId);
    query.setParameter("candidateId", candidateId);
    query.setParameter("sourceOrder", sourceOrder);
    query.setParameter("questionNo", questionNo);
    query.setParameter("pageRange", pageRange);
    query.setParameter("markdownSpan", markdownSpan);
    query.setParameter("blockIds", blockIds);
    query.setParameter("evidence", evidenceJson);
    query.setParameter("jobId", jobId);
    query.executeUpdate();
  }

  /** 把候选当前的配图镜像写回正式题，对照 Python {@code _copy_candidate_content} 的 figures。 */
  public void setQuestionFigures(UUID questionId, String figuresJson) {
    Query query =
        em.createNativeQuery(
            "UPDATE questions SET figures = CAST(:figures AS jsonb) WHERE id = :id");
    query.setParameter("figures", figuresJson);
    query.setParameter("id", questionId);
    query.executeUpdate();
  }

  /** 清空一级缓存：响应投影必须在原生写之后重新读，不能命中锁快照留下的旧实体。 */
  public void clear() {
    em.clear();
  }

  /** 宽松解析 JSONB 文本；SQL NULL 与非法 JSON 都按 null 处理。 */
  static JsonNode parse(String value) {
    if (value == null) return null;
    try {
      return JSON.readTree(value);
    } catch (JsonProcessingException error) {
      return null;
    }
  }

  private final EntityManager em;

  /** 注入 JPA EntityManager；所有语句都在调用方事务内执行。 */
  public CandidateReviewQueries(EntityManager em) {
    this.em = em;
  }
}
