/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/QuestionQueries.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.math.BigInteger;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/**
 * 题目读投影的 SQL。只拼静态片段；用户值一律绑定。
 *
 * <p>对照 {@code backend/app/services/questions/queries.py} 与 {@code
 * backend/app/services/papers/queries.py}： 关键词同时匹配题干/答案文本与数字题号、LIKE 通配符按字面量转义、来源条件用 EXISTS
 * 去重、展示题号取“同一题目 全部试卷引用一致且非空”的原卷题号。没有写入方法。
 */
@Repository
public class QuestionQueries {
  /** 列表过滤条件，与 Python {@code list_questions} 的查询参数一一对应。 */
  public record Filters(
      String q,
      String subject,
      String questionType,
      String grade,
      Integer examYear,
      String region,
      String examType,
      String qualityStatus,
      BigInteger page,
      int pageSize) {}

  /** 列表行：题目实体与其关联试卷数。 */
  public record Row(QuestionEntity question, long paperCount) {}

  /** 题目分页查询结果：行、总数与展示题号映射。 */
  public record Page(List<Row> rows, long total, Map<UUID, String> displayNumbers) {}

  /** 题目与试卷的关联行，用于“题目所在试卷”响应。 */
  public record PaperLink(
      UUID paperId,
      String paperTitle,
      int sourceOrder,
      String questionNo,
      Integer examYear,
      String region,
      String examType) {}

  /** 单一确认候选的题图证据；JSONB 在此按文本读出，再由服务层解析（不引入可写映射）。 */
  public record CandidateFigures(String figures, String splitEvidence) {}

  private final EntityManager em;

  /** 注入 JPA EntityManager；所有语句都在调用方事务内执行。 */
  public QuestionQueries(EntityManager em) {
    this.em = em;
  }

  /** 题目列表：过滤、计数、分页，并补齐题数与展示题号。 */
  public Page list(Filters filters) {
    Map<String, Object> params = new HashMap<>();
    String where = where(filters, params);
    Query totalQuery =
        bind(em.createNativeQuery("SELECT count(*) FROM questions q" + where), params);
    long total = ((Number) totalQuery.getSingleResult()).longValue();
    BigInteger offset =
        filters.page().subtract(BigInteger.ONE).multiply(BigInteger.valueOf(filters.pageSize()));
    if (offset.compareTo(BigInteger.valueOf(Integer.MAX_VALUE)) > 0) {
      return new Page(List.of(), total, Map.of());
    }
    Query pageQuery =
        bind(
            em.createNativeQuery(
                "SELECT q.* FROM questions q" + where + " ORDER BY q.created_at DESC, q.id DESC",
                QuestionEntity.class),
            params);
    pageQuery.setFirstResult(offset.intValueExact());
    pageQuery.setMaxResults(filters.pageSize());
    @SuppressWarnings("unchecked")
    List<QuestionEntity> questions = pageQuery.getResultList();
    if (questions.isEmpty()) return new Page(List.of(), total, Map.of());
    List<UUID> ids = questions.stream().map(QuestionEntity::getId).toList();
    Map<UUID, Long> counts = paperCounts(ids);
    List<Row> rows =
        questions.stream().map(q -> new Row(q, counts.getOrDefault(q.getId(), 0L))).toList();
    return new Page(rows, total, displayNumbers(ids));
  }

  /**
   * 详情读：先在当前事务内锁定 questions 行（对齐 Python {@code question_detail} 的 {@code
   * with_for_update}），再读同一事务的关系投影。返回 null 表示不存在。
   */
  public QuestionEntity lockForDetail(UUID questionId) {
    Query lock = em.createNativeQuery("SELECT id FROM questions WHERE id = :questionId FOR UPDATE");
    lock.setParameter("questionId", questionId);
    if (lock.getResultList().isEmpty()) return null;
    Query load =
        em.createNativeQuery(
            "SELECT q.* FROM questions q WHERE q.id = :questionId", QuestionEntity.class);
    load.setParameter("questionId", questionId);
    return (QuestionEntity) load.getSingleResult();
  }

  /** 题目存在性判定，供详情之外的关联入口先做 404 判断。 */
  public boolean exists(UUID questionId) {
    Query query = em.createNativeQuery("SELECT id FROM questions WHERE id = :questionId");
    query.setParameter("questionId", questionId);
    return !query.getResultList().isEmpty();
  }

  /** 按 id 读取题目（不加锁），不存在时返回 null。 */
  public QuestionEntity find(UUID questionId) {
    return em.find(QuestionEntity.class, questionId);
  }

  /** 重复候选行：候选摘要字段加所属试卷。 */
  public record DuplicateRow(
      UUID id,
      UUID paperId,
      String paperTitle,
      String questionNo,
      String questionType,
      String stemText,
      String status,
      Double duplicateSimilarity,
      String duplicateEvidence,
      OffsetDateTime createdAt) {}

  /** 判为重复于该题的候选，按 created_at,id 倒序；不做审核队列可见性过滤。 */
  public List<DuplicateRow> duplicateCandidates(UUID questionId) {
    Query query =
        em.createNativeQuery(
            "SELECT c.id, p.id, p.paper_title, c.question_no, c.question_type::text,"
                + " c.stem_text, c.status::text, c.duplicate_similarity::float8,"
                + " c.duplicate_evidence::text, c.created_at"
                + " FROM question_candidates c JOIN import_jobs j ON j.id = c.import_job_id"
                + " JOIN papers p ON p.id = j.paper_id"
                + " WHERE c.duplicate_of_question_id = :questionId"
                + " ORDER BY c.created_at DESC, c.id DESC");
    query.setParameter("questionId", questionId);
    List<DuplicateRow> rows = new ArrayList<>();
    for (Object raw : query.getResultList()) {
      Object[] row = (Object[]) raw;
      rows.add(
          new DuplicateRow(
              (UUID) row[0],
              (UUID) row[1],
              (String) row[2],
              (String) row[3],
              (String) row[4],
              (String) row[5],
              (String) row[6],
              row[7] == null ? null : ((Number) row[7]).doubleValue(),
              (String) row[8],
              JdbcValues.timestamp(row[9])));
    }
    return rows;
  }

  /** 题目关联的试卷数量。 */
  public long paperCount(UUID questionId) {
    Query query =
        em.createNativeQuery(
            "SELECT count(id) FROM paper_questions WHERE question_id = :questionId");
    query.setParameter("questionId", questionId);
    return ((Number) query.getSingleResult()).longValue();
  }

  /** 题图引用按 position 保序；role 为空时同样返回该行（响应里不出现 role 字段）。 */
  public List<FigureReferenceEntity> figures(UUID questionId) {
    Query query =
        em.createNativeQuery(
            "SELECT f.* FROM question_figure_references f WHERE f.question_id = :questionId"
                + " ORDER BY f.position",
            FigureReferenceEntity.class);
    query.setParameter("questionId", questionId);
    @SuppressWarnings("unchecked")
    List<FigureReferenceEntity> rows = query.getResultList();
    return rows;
  }

  /** 至多两条确认候选，用于“单一来源才可推断 role”的读取期投影。 */
  public List<CandidateFigures> candidateFigures(UUID questionId) {
    Query query =
        em.createNativeQuery(
            "SELECT c.figures::text, c.split_evidence::text FROM question_candidates c"
                + " JOIN paper_questions pq ON pq.candidate_id = c.id"
                + " WHERE pq.question_id = :questionId LIMIT 2");
    query.setParameter("questionId", questionId);
    List<CandidateFigures> rows = new ArrayList<>();
    for (Object raw : query.getResultList()) {
      Object[] row = (Object[]) raw;
      rows.add(new CandidateFigures((String) row[0], (String) row[1]));
    }
    return rows;
  }

  /** 试卷关联：exam_year 倒序且 NULL 最后，其次试卷创建时间倒序（对齐 Python question_papers）。 */
  public List<PaperLink> papers(UUID questionId) {
    Query query =
        em.createNativeQuery(
            "SELECT p.id, p.paper_title, pq.source_order, pq.question_no, p.exam_year, p.region,"
                + " p.exam_type FROM paper_questions pq JOIN papers p ON p.id = pq.paper_id"
                + " WHERE pq.question_id = :questionId"
                + " ORDER BY p.exam_year DESC NULLS LAST, p.created_at DESC");
    query.setParameter("questionId", questionId);
    List<PaperLink> links = new ArrayList<>();
    for (Object raw : query.getResultList()) {
      Object[] row = (Object[]) raw;
      links.add(
          new PaperLink(
              (UUID) row[0],
              (String) row[1],
              ((Number) row[2]).intValue(),
              (String) row[3],
              row[4] == null ? null : ((Number) row[4]).intValue(),
              (String) row[5],
              (String) row[6]));
    }
    return links;
  }

  /** 审计事件：question_id 或 (entity_type='question' AND entity_id) 命中，同一时间按 id 倒序。 */
  public List<AuditEventEntity> auditEvents(UUID questionId) {
    Query query =
        em.createNativeQuery(
            "SELECT a.* FROM audit_events a WHERE a.question_id = :questionId"
                + " OR (a.entity_type = 'question' AND a.entity_id = :questionId)"
                + " ORDER BY a.created_at DESC, a.id DESC",
            AuditEventEntity.class);
    query.setParameter("questionId", questionId);
    @SuppressWarnings("unchecked")
    List<AuditEventEntity> rows = query.getResultList();
    return rows;
  }

  /** 展示题号：只用同一题目的全部试卷引用中一致且非空的原卷题号。 */
  public Map<UUID, String> displayNumbers(List<UUID> questionIds) {
    if (questionIds.isEmpty()) return Map.of();
    Query query =
        em.createNativeQuery(
            "SELECT pq.question_id, pq.question_no FROM paper_questions pq WHERE pq.question_id IN ("
                + markers(questionIds, "display")
                + ")");
    bindIds(query, questionIds, "display");
    Map<UUID, Set<String>> grouped = new LinkedHashMap<>();
    for (Object raw : query.getResultList()) {
      Object[] row = (Object[]) raw;
      grouped.computeIfAbsent((UUID) row[0], key -> new HashSet<>()).add((String) row[1]);
    }
    Map<UUID, String> numbers = new LinkedHashMap<>();
    grouped.forEach(
        (id, values) -> {
          if (values.size() == 1 && !values.contains(null))
            numbers.put(id, values.iterator().next());
        });
    return numbers;
  }

  private Map<UUID, Long> paperCounts(List<UUID> questionIds) {
    Query query =
        em.createNativeQuery(
            "SELECT question_id, count(id) FROM paper_questions WHERE question_id IN ("
                + markers(questionIds, "count")
                + ") GROUP BY question_id");
    bindIds(query, questionIds, "count");
    Map<UUID, Long> counts = new HashMap<>();
    for (Object raw : query.getResultList()) {
      Object[] row = (Object[]) raw;
      counts.put((UUID) row[0], ((Number) row[1]).longValue());
    }
    return counts;
  }

  private static String markers(List<UUID> ids, String prefix) {
    List<String> markers = new ArrayList<>();
    for (int index = 0; index < ids.size(); index++) markers.add(":" + prefix + index);
    return String.join(",", markers);
  }

  private static void bindIds(Query query, List<UUID> ids, String prefix) {
    for (int index = 0; index < ids.size(); index++)
      query.setParameter(prefix + index, ids.get(index));
  }

  private static String where(Filters filters, Map<String, Object> params) {
    List<String> conditions = new ArrayList<>();
    if (filters.q() != null && !filters.q().isEmpty()) {
      params.put("pattern", "%" + escapeLike(filters.q()) + "%");
      StringBuilder text =
          new StringBuilder(
              "(q.stem_text ILIKE :pattern ESCAPE '\\' OR q.answer_text ILIKE :pattern ESCAPE '\\'");
      if (isDigits(filters.q())) {
        text.append(" OR q.question_number = :number");
        params.put("number", new BigInteger(filters.q()));
      }
      text.append(')');
      conditions.add(text.toString());
    }
    if (filters.subject() != null) {
      conditions.add("q.subject = :subject");
      params.put("subject", filters.subject());
    }
    if (filters.questionType() != null) {
      conditions.add("q.question_type = CAST(:questionType AS question_type_enum)");
      params.put("questionType", filters.questionType());
    }
    if (filters.grade() != null) {
      conditions.add("q.grade = :grade");
      params.put("grade", filters.grade());
    }
    if (filters.qualityStatus() != null) {
      conditions.add("q.quality_status = CAST(:qualityStatus AS question_quality_status_enum)");
      params.put("qualityStatus", filters.qualityStatus());
    }
    // 来源条件用 EXISTS：同一题关联多份符合年份的试卷时不得放大 total 或重复行。
    List<String> source = new ArrayList<>();
    if (filters.examYear() != null) {
      source.add("p.exam_year = :examYear");
      params.put("examYear", filters.examYear());
    }
    if (filters.region() != null) {
      source.add("p.region = :region");
      params.put("region", filters.region());
    }
    if (filters.examType() != null) {
      source.add("p.exam_type = :examType");
      params.put("examType", filters.examType());
    }
    if (!source.isEmpty()) {
      conditions.add(
          "EXISTS (SELECT 1 FROM paper_questions pq JOIN papers p ON p.id = pq.paper_id"
              + " WHERE pq.question_id = q.id AND "
              + String.join(" AND ", source)
              + ")");
    }
    if (conditions.isEmpty()) return "";
    return " WHERE " + String.join(" AND ", conditions);
  }

  /** 先转义反斜杠，再转义 PostgreSQL LIKE 通配符；q=% 只按字面量匹配。 */
  private static String escapeLike(String value) {
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_");
  }

  /** Python str.isdigit() 的等价判定：至少一位且全部为数字（含 Unicode 数字）。 */
  private static boolean isDigits(String value) {
    return !value.isEmpty() && value.codePoints().allMatch(Character::isDigit);
  }

  private static Query bind(Query query, Map<String, Object> params) {
    params.forEach(query::setParameter);
    return query;
  }
}
