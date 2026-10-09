/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ModelUsageService.java）。
 */
package com.mathagent.backend.application;

import com.mathagent.backend.domain.MicrosPrice;
import com.mathagent.backend.security.JwtIdentity;
import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.time.ZonedDateTime;
import java.time.format.DateTimeFormatter;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 模型用量的查询，对照 Python {@code model_usage.py}。
 *
 * <p>两个容易做错的点：
 *
 * <ul>
 *   <li>**时间窗按北京自然日算**：起点是「今天 00:00（+08:00）」往前推 N-1 天，不是 UTC 日界。
 *   <li>**诊断调用默认不计入**：`models` / `provider_test` / `binding_test` / 两个 playground
 *       都排除；勾选「包含测试」只额外纳入两个 test，其余诊断仍排除。
 * </ul>
 */
@Service
public class ModelUsageService {
  /** 时间窗到天数的映射。 */
  private static final Map<String, Integer> WINDOW_DAYS = Map.of("today", 1, "7d", 7, "30d", 30);

  /** 允许的排序键。 */
  private static final List<String> SORTS = List.of("recent", "tokens", "cost");

  /** 分页上限。 */
  private static final int MAX_PAGE_SIZE = 100;

  /** 连接测试类操作：勾选「包含测试」时只额外纳入这两个。 */
  private static final List<String> TEST_OPERATIONS = List.of("provider_test", "binding_test");

  /** 全部诊断操作，默认一律排除。 */
  private static final List<String> DIAGNOSTIC_OPERATIONS =
      List.of("models", "provider_test", "binding_test", "embedding_playground", "llm_playground");

  /** 任务已删除时的标题文案 —— 调用方不需要再判空。 */
  private static final String DELETED_TASK_TITLE = "已删除的任务";

  /** 提供方已删除时的名称文案。 */
  private static final String DELETED_PROVIDER_NAME = "已删除的服务商";

  /**
   * 通用聚合列，与 Python 的 {@code _aggregates()} 逐列对应。
   *
   * <p>{@code cost_micros} **没有** coalesce：全部未定价时留空，界面才能如实显示「未定价」 而不是 0 元。顺序即投影顺序，改动要同步 {@link
   * #taskItem} 与 {@link #purposeItem}。
   */
  private static final String AGGREGATES =
      " count(*) AS calls,"
          + " count(*) FILTER (WHERE a.status <> 'succeeded') AS failed_calls,"
          + " count(*) FILTER (WHERE a.token_usage IS NULL) AS unknown_usage_calls,"
          + " count(*) FILTER (WHERE a.cost_micros IS NULL AND a.input_tokens IS NOT NULL"
          + " AND a.output_tokens IS NOT NULL) AS unpriced_calls,"
          + " coalesce(sum(a.input_tokens), 0) AS input_tokens,"
          + " coalesce(sum(a.output_tokens), 0) AS output_tokens,"
          + " coalesce(sum(a.token_usage), 0) AS total_tokens,"
          + " sum(a.cost_micros) AS cost_micros";

  /** 任务投影的列顺序：task_id、8 个聚合列、首末调用时间、任务状态与三级标题来源。 */
  private static final String TASK_COLUMNS =
      "a.task_id::text,"
          + AGGREGATES
          + ", min(a.created_at), max(a.created_at),"
          + " j.status::text, p.source_title, p.paper_title, j.source_url";

  /** 任务投影的 FROM/JOIN：任务删除后用量仍保留，所以两个 join 都必须是 outer。 */
  private static final String TASK_JOINS =
      " FROM model_call_attempts a LEFT JOIN import_jobs j ON j.id = a.task_id"
          + " LEFT JOIN papers p ON p.id = j.paper_id";

  /** 任务投影的分组键。 */
  private static final String TASK_GROUPS =
      "a.task_id, j.status, p.source_title, p.paper_title, j.source_url";

  /** 网关状态到界面稳定枚举的收敛表，与 Python 的 {@code _STATUS_LABELS} 一致。 */
  private static final Map<String, String> STATUS_LABELS =
      Map.ofEntries(
          Map.entry("succeeded", "succeeded"),
          Map.entry("upstream_http_4xx", "upstream_error"),
          Map.entry("upstream_http_5xx", "upstream_error"),
          Map.entry("gateway_rejected", "upstream_error"),
          Map.entry("upstream_timeout", "timeout"),
          Map.entry("upstream_network_error", "network_error"),
          Map.entry("upstream_tls_error", "network_error"),
          Map.entry("upstream_invalid_response", "invalid_response"),
          Map.entry("cancelled", "cancelled"));

  /** 明细一次最多返回多少行，超出置 truncated。 */
  private static final int DETAIL_ROW_LIMIT = 1000;

  /** 连接测试在按用途分组时单独成组，用的就是这个名字。 */
  private static final String CONNECTION_TEST_PURPOSE = "tests";

  /** 用途的中文展示名；与 Python 的 {@code _PURPOSE_LABELS} 一致，随接口直接返回给前端。 */
  private static final Map<String, String> PURPOSE_LABELS =
      Map.ofEntries(
          Map.entry("question_split", "切题模型"),
          Map.entry("question_layout", "题目定位模型"),
          Map.entry("question_extract_vision", "视觉识别模型"),
          Map.entry("question_extract_text", "逐题文本识别模型"),
          Map.entry("question_recognize_independent", "独立视觉识别模型"),
          Map.entry("question_recognition_compare", "冲突比较模型"),
          Map.entry("question_recognition_recheck", "一次视觉复核模型"),
          Map.entry("metadata_analyze", "元数据分析模型"),
          Map.entry("metadata_review", "元数据复核模型"),
          Map.entry("question_embedding", "题目向量"),
          Map.entry("llm_analyzer", "分析大模型"),
          Map.entry("llm_auditor", "审核大模型"),
          Map.entry("mineru_ocr", "MinerU OCR"),
          Map.entry(CONNECTION_TEST_PURPOSE, "连接测试"));

  /** 用途的中文展示名；未登记的用途原样返回代码，避免出现无法辨认的兜底文案。 */
  private static String purposeLabel(Object purpose) {
    String key = String.valueOf(purpose);
    return PURPOSE_LABELS.getOrDefault(key, key);
  }

  /** 跨过这个跨度后，「全部」窗口的趋势按月分桶。 */
  private static final long MONTH_SERIES_DAYS = 60;

  /** 北京时区：时间窗按自然日算。 */
  private static final ZoneId SHANGHAI = ZoneId.of("Asia/Shanghai");

  private final EntityManager em;

  /** 注入 JPA EntityManager。 */
  public ModelUsageService(EntityManager em) {
    this.em = em;
  }

  /** 任务明细响应。 */
  public record Tasks(
      String window,
      boolean includeTests,
      String sort,
      int page,
      int pageSize,
      long total,
      List<Map<String, Object>> items) {}

  /**
   * 时间窗内有生产调用的全部导入任务，可排序与分页。
   *
   * <p>任务已删除时用量仍保留（调用记录不随任务级联删除），此时 {@code task_exists=false}、 标题给固定文案。
   */
  @Transactional(readOnly = true)
  public Tasks listTasks(String window, boolean includeTests, String sort, int page, int pageSize) {
    requireAdmin();
    if (!WINDOW_DAYS.containsKey(window) && !"all".equals(window)) {
      throw new InvalidUsageQuery(
          "literal_error", "window", "Input should be 'today', '7d', '30d' or 'all'", window);
    }
    if (!SORTS.contains(sort)) {
      throw new InvalidUsageQuery(
          "literal_error", "sort", "Input should be 'recent', 'tokens' or 'cost'", sort);
    }
    if (page < 1) {
      throw new InvalidUsageQuery(
          "greater_than_equal", "page", "Input should be greater than or equal to 1", page);
    }
    if (pageSize < 1 || pageSize > MAX_PAGE_SIZE) {
      throw new InvalidUsageQuery(
          "less_than_equal",
          "page_size",
          "Input should be less than or equal to " + MAX_PAGE_SIZE,
          pageSize);
    }
    budget();

    List<String> excluded = excludedOperations(includeTests);
    Instant end = Instant.now();
    Instant start = windowStart(window, end, excluded);
    String where =
        TASK_JOINS
            + " WHERE a.task_id IS NOT NULL AND a.created_at >= :start AND a.created_at < :end"
            + operationFilter(excluded);
    Query count =
        em.createNativeQuery(
            "SELECT count(*) FROM (SELECT a.task_id" + where + " GROUP BY " + TASK_GROUPS + ") t");
    bindWindow(count, start, end, excluded);
    long total = ((Number) count.getSingleResult()).longValue();

    Query query =
        em.createNativeQuery(
            "SELECT "
                + TASK_COLUMNS
                + where
                + " GROUP BY "
                + TASK_GROUPS
                + orderBy(sort)
                + " LIMIT :limit OFFSET :offset");
    bindWindow(query, start, end, excluded);
    query.setParameter("limit", pageSize);
    query.setParameter("offset", (page - 1) * pageSize);
    List<Map<String, Object>> items = new ArrayList<>();
    for (Object raw : query.getResultList()) items.add(taskItem((Object[]) raw));
    return new Tasks(window, includeTests, sort, page, pageSize, total, items);
  }

  /** 单个任务行；任务已删除时标题给固定文案。 */
  private static Map<String, Object> taskItem(Object[] row) {
    String status = (String) row[11];
    boolean exists = status != null;
    String sourceTitle = (String) row[12];
    String paperTitle = (String) row[13];
    String sourceUrl = (String) row[14];
    Map<String, Object> item = new LinkedHashMap<>();
    item.put("task_id", row[0]);
    item.put(
        "title", exists ? firstNonBlank(sourceTitle, paperTitle, sourceUrl) : DELETED_TASK_TITLE);
    item.put("task_exists", exists);
    item.put("status", status);
    item.put("calls", ((Number) row[1]).longValue());
    item.put("failed_calls", ((Number) row[2]).longValue());
    item.put("input_tokens", ((Number) row[5]).longValue());
    item.put("output_tokens", ((Number) row[6]).longValue());
    item.put("total_tokens", ((Number) row[7]).longValue());
    // 费用不补 0：全部未定价时留空，界面才能如实显示「未定价」而不是 0 元。
    item.put("cost_micros", row[8] == null ? null : ((Number) row[8]).longValue());
    item.put("unknown_usage_calls", ((Number) row[3]).longValue());
    item.put("first_call_at", iso(row[9]));
    item.put("last_call_at", iso(row[10]));
    return item;
  }

  /** 按用途小计的一行：4 个聚合字段，不含 unpriced（那是汇总口径才有的）。 */
  private static Map<String, Object> purposeItem(Object[] row) {
    Map<String, Object> item = new LinkedHashMap<>();
    item.put("calls", ((Number) row[1]).longValue());
    item.put("input_tokens", ((Number) row[5]).longValue());
    item.put("output_tokens", ((Number) row[6]).longValue());
    item.put("total_tokens", ((Number) row[7]).longValue());
    item.put("cost_micros", row[8] == null ? null : ((Number) row[8]).longValue());
    return item;
  }

  /** 汇总口径的一行：8 个聚合字段全给。 */
  private static Map<String, Object> summaryItem(Object[] row) {
    Map<String, Object> item = new LinkedHashMap<>();
    item.put("calls", ((Number) row[0]).longValue());
    item.put("failed_calls", ((Number) row[1]).longValue());
    item.put("unknown_usage_calls", ((Number) row[2]).longValue());
    item.put("unpriced_calls", ((Number) row[3]).longValue());
    item.put("input_tokens", ((Number) row[4]).longValue());
    item.put("output_tokens", ((Number) row[5]).longValue());
    item.put("total_tokens", ((Number) row[6]).longValue());
    item.put("cost_micros", row[7] == null ? null : ((Number) row[7]).longValue());
    return item;
  }

  /** 查询预算：与 Python 的 statement_timeout 同一口径，避免慢查询拖住请求。 */
  private void budget() {
    em.createNativeQuery("SELECT set_config('statement_timeout', '5000ms', true)")
        .getSingleResult();
  }

  /** 排序：recent 按最后一次调用，tokens 按总量，cost 按费用（未定价排在最后）。 */
  private static String orderBy(String sort) {
    return switch (sort) {
      case "tokens" -> " ORDER BY coalesce(sum(a.token_usage), 0) DESC, a.task_id";
      case "cost" -> " ORDER BY sum(a.cost_micros) DESC NULLS LAST, a.task_id";
      default -> " ORDER BY max(a.created_at) DESC, a.task_id";
    };
  }

  /** 默认排除全部诊断操作；勾选后只额外纳入两个 test。 */
  private static List<String> excludedOperations(boolean includeTests) {
    if (!includeTests) return DIAGNOSTIC_OPERATIONS;
    List<String> excluded = new ArrayList<>(DIAGNOSTIC_OPERATIONS);
    excluded.removeAll(TEST_OPERATIONS);
    return excluded;
  }

  /** 诊断操作的排除条件；用逐项标记，不用 IN 列表参数绑定。 */
  private static String operationFilter(List<String> excluded) {
    if (excluded.isEmpty()) return "";
    StringBuilder sql = new StringBuilder(" AND a.operation NOT IN (");
    for (int index = 0; index < excluded.size(); index++) {
      if (index > 0) sql.append(',');
      sql.append(":op").append(index);
    }
    return sql.append(')').toString();
  }

  /** 绑定时间窗与排除项。 */
  private static void bindWindow(Query query, Instant start, Instant end, List<String> excluded) {
    query.setParameter("start", java.sql.Timestamp.from(start));
    query.setParameter("end", java.sql.Timestamp.from(end));
    for (int index = 0; index < excluded.size(); index++) {
      query.setParameter("op" + index, excluded.get(index));
    }
  }

  /**
   * 时间窗起点：按**北京自然日**算，「今天」是北京当天 00:00，「近 7 天」再往前推 6 天。
   *
   * <p>「全部」取最早一条符合条件记录的当天 00:00；没有任何记录时退回今天 00:00。
   */
  private Instant windowStart(String window, Instant end, List<String> excluded) {
    Instant todayStart = end.atZone(SHANGHAI).toLocalDate().atStartOfDay(SHANGHAI).toInstant();
    if (!"all".equals(window)) {
      return todayStart.minus(WINDOW_DAYS.get(window) - 1, ChronoUnit.DAYS);
    }
    // 起点取全部调用的最早一条 —— Python 的 _window_start 只带操作条件，**不含** task_id 过滤。
    // 加上它会让「全部」窗口的起点晚于 Python（无任务的诊断调用往往更早）。
    Query query =
        em.createNativeQuery(
            "SELECT min(a.created_at) FROM model_call_attempts a WHERE true"
                + operationFilter(excluded));
    for (int index = 0; index < excluded.size(); index++) {
      query.setParameter("op" + index, excluded.get(index));
    }
    Object earliest = query.getSingleResult();
    if (earliest == null) return todayStart;
    Instant moment = toInstant(earliest);
    return moment.atZone(SHANGHAI).toLocalDate().atStartOfDay(SHANGHAI).toInstant();
  }

  /** 取第一个非空白值；全为空返回 null。 */
  private static String firstNonBlank(String... values) {
    for (String value : values) {
      if (value != null && !value.isBlank()) return value;
    }
    return null;
  }

  /**
   * 时间戳转 Python {@code datetime.isoformat()} 形状。
   *
   * <p>这两条路由在 Python 侧没有 {@code response_model}，走的是 FastAPI 的 jsonable_encoder， 所以是显式偏移量 {@code
   * +00:00} 而不是 Pydantic 的 {@code Z}；微秒非零时补满六位。 写成 {@code Z} 会让前端的日期解析与本地时区显示都对不上。
   */
  private static String iso(Object value) {
    if (value == null) return null;
    OffsetDateTime moment = toInstant(value).atOffset(ZoneOffset.UTC);
    String text = moment.format(DateTimeFormatter.ofPattern("uuuu-MM-dd'T'HH:mm:ss"));
    if (moment.getNano() != 0) {
      text += String.format(Locale.ROOT, ".%06d", moment.getNano() / 1000);
    }
    return text + moment.format(DateTimeFormatter.ofPattern("xxx"));
  }

  /** 把 JDBC 取回的时间戳统一成 Instant。 */
  private static Instant toInstant(Object value) {
    if (value instanceof java.sql.Timestamp stamp) return stamp.toInstant();
    if (value instanceof OffsetDateTime offset) return offset.toInstant();
    if (value instanceof Instant instant) return instant;
    if (value instanceof java.time.LocalDateTime local) return local.toInstant(ZoneOffset.UTC);
    throw new IllegalStateException("unsupported timestamp type");
  }

  /** 单个任务的用量明细响应。 */
  public record Detail(
      Map<String, Object> task,
      boolean truncated,
      List<Map<String, Object>> byPurpose,
      List<Map<String, Object>> calls) {}

  /**
   * 单个导入任务的用量：汇总、按用途小计与逐次调用明细。
   *
   * <p>**任务不存在也返回 200**，给一份全零的汇总 —— Python 侧同样不判存在性。调用记录不随任务级联删除， 所以「任务已删除」和「任务还没调用过」是两种不同的展示，由
   * {@code task_exists} 区分。
   *
   * <p>明细超过 1000 行时截断并置 {@code truncated}，不静默丢数据。
   */
  @Transactional(readOnly = true)
  public Detail taskDetail(String taskIdRaw, boolean includeTests) {
    requireAdmin();
    UUID taskId;
    try {
      taskId = UUID.fromString(taskIdRaw);
    } catch (IllegalArgumentException error) {
      throw new InvalidUsageQuery(
          "uuid_parsing",
          "task_id",
          "Input should be a valid UUID, unable to parse string as a UUID",
          taskIdRaw);
    }
    budget();
    List<String> excluded = excludedOperations(includeTests);
    String scoped = " WHERE a.task_id = :taskId" + operationFilter(excluded);

    Query summary =
        em.createNativeQuery(
            "SELECT " + TASK_COLUMNS + TASK_JOINS + scoped + " GROUP BY " + TASK_GROUPS);
    bindTask(summary, taskId, excluded);
    List<?> summaryRows = summary.getResultList();
    Map<String, Object> task =
        summaryRows.isEmpty() ? emptyTask(taskId) : taskItem((Object[]) summaryRows.get(0));

    List<Map<String, Object>> byPurpose = new ArrayList<>();
    for (Object raw : purposeQuery(scoped, excluded, taskId).getResultList()) {
      Object[] purposeRow = (Object[]) raw;
      Map<String, Object> item = new LinkedHashMap<>();
      item.put("purpose", purposeRow[0]);
      item.put("label", purposeLabel(purposeRow[0]));
      item.putAll(purposeItem(purposeRow));
      byPurpose.add(item);
    }

    // 序号按逻辑调用分组、按发生顺序编号 —— 同一次逻辑调用的重试依次是 1、2、3。
    Query calls =
        em.createNativeQuery(
            "SELECT a.attempt_id::text, a.logical_call_id::text, a.created_at, a.operation,"
                + " a.purpose, a.model, a.status, a.duration_ms, a.input_tokens, a.output_tokens,"
                + " a.token_usage, a.cost_micros, a.fallback_reason,"
                + " row_number() OVER (PARTITION BY a.logical_call_id"
                + " ORDER BY a.created_at, a.attempt_id)"
                + " FROM model_call_attempts a"
                + scoped
                + " ORDER BY a.created_at, a.attempt_id LIMIT "
                + (DETAIL_ROW_LIMIT + 1));
    bindTask(calls, taskId, excluded);
    List<?> callRows = calls.getResultList();
    boolean truncated = callRows.size() > DETAIL_ROW_LIMIT;
    List<Map<String, Object>> items = new ArrayList<>();
    for (Object raw : callRows.subList(0, Math.min(callRows.size(), DETAIL_ROW_LIMIT))) {
      items.add(callItem((Object[]) raw));
    }
    return new Detail(task, truncated, byPurpose, items);
  }

  /** 任务没有任何符合条件调用时的汇总：全零，且不假装任务存在。 */
  private static Map<String, Object> emptyTask(UUID taskId) {
    Map<String, Object> item = new LinkedHashMap<>();
    item.put("task_id", taskId.toString());
    item.put("title", DELETED_TASK_TITLE);
    item.put("task_exists", false);
    item.put("status", null);
    item.put("calls", 0L);
    item.put("failed_calls", 0L);
    item.put("input_tokens", 0L);
    item.put("output_tokens", 0L);
    item.put("total_tokens", 0L);
    item.put("cost_micros", null);
    item.put("unknown_usage_calls", 0L);
    item.put("first_call_at", null);
    item.put("last_call_at", null);
    return item;
  }

  /** 单次调用的明细行；连接测试的用途统一显示成 tests。 */
  private static Map<String, Object> callItem(Object[] row) {
    String operation = (String) row[3];
    Map<String, Object> item = new LinkedHashMap<>();
    item.put("attempt_id", row[0]);
    item.put("logical_call_id", row[1]);
    item.put("created_at", iso(row[2]));
    Object purpose = TEST_OPERATIONS.contains(operation) ? CONNECTION_TEST_PURPOSE : row[4];
    item.put("purpose", purpose);
    item.put("label", purposeLabel(purpose));
    item.put("model", row[5]);
    item.put("status", STATUS_LABELS.getOrDefault((String) row[6], "other"));
    item.put("attempt", ((Number) row[13]).longValue());
    item.put("duration_ms", number(row[7]));
    item.put("input_tokens", number(row[8]));
    item.put("output_tokens", number(row[9]));
    item.put("total_tokens", number(row[10]));
    item.put("cost_micros", number(row[11]));
    item.put("fallback_reason", row[12]);
    return item;
  }

  /** 可空整数的统一投影：JDBC 各驱动给的数值类型不一致，这里收敛成 Long。 */
  private static Long number(Object value) {
    return value == null ? null : ((Number) value).longValue();
  }

  /**
   * 按用途小计；连接测试单独成组，其余用调用记录自己的用途。
   *
   * <p>{@code conditions} 只带 WHERE 条件，FROM 由本方法自己拼 —— 调用方传进来的前缀若也带 FROM， 会拼出两个 FROM 直接语法错。
   */
  private Query purposeQuery(String conditions, List<String> excluded, UUID taskId) {
    Query query =
        em.createNativeQuery(
            "SELECT CASE WHEN a.operation IN (:test0, :test1) THEN '"
                + CONNECTION_TEST_PURPOSE
                + "' ELSE a.purpose END,"
                + AGGREGATES
                + " FROM model_call_attempts a"
                + conditions
                + " GROUP BY 1 ORDER BY count(*) DESC, 1");
    query.setParameter("test0", TEST_OPERATIONS.get(0));
    query.setParameter("test1", TEST_OPERATIONS.get(1));
    for (int index = 0; index < excluded.size(); index++) {
      query.setParameter("op" + index, excluded.get(index));
    }
    if (taskId != null) query.setParameter("taskId", taskId);
    return query;
  }

  /** 绑定任务明细查询的公共参数。 */
  private static void bindTask(Query query, UUID taskId, List<String> excluded) {
    query.setParameter("taskId", taskId);
    for (int index = 0; index < excluded.size(); index++) {
      query.setParameter("op" + index, excluded.get(index));
    }
  }

  /**
   * 用量总览：汇总、趋势、按用途与按模型。
   *
   * <p>与任务明细不同，汇总**不要求调用挂在任务上** —— 没有任务的诊断调用同样计入总量。
   */
  @Transactional(readOnly = true)
  public Map<String, Object> summary(String window, boolean includeTests) {
    requireAdmin();
    if (!WINDOW_DAYS.containsKey(window) && !"all".equals(window)) {
      throw new InvalidUsageQuery(
          "literal_error", "window", "Input should be 'today', '7d', '30d' or 'all'", window);
    }
    budget();
    List<String> excluded = excludedOperations(includeTests);
    Instant end = Instant.now();
    Instant start = windowStart(window, end, excluded);
    // 与 Python 的 `end - start > timedelta(days=60)` 同判据：toDays() 会截断，
    // 正好 60 天出头时会把「按月」判成「按天」。
    boolean monthly =
        "all".equals(window)
            && Duration.between(start, end).compareTo(Duration.ofDays(MONTH_SERIES_DAYS)) > 0;
    String granularity = monthly ? "month" : "day";
    // 只带 WHERE、不带 FROM：各条查询自己拼 FROM —— 按模型那条要额外 join 两张表，
    // 共用一个带 FROM 的前缀会拼出两个 FROM。
    String conditions =
        " WHERE a.created_at >= :start AND a.created_at < :end" + operationFilter(excluded);

    Query totals =
        em.createNativeQuery(
            "SELECT "
                + AGGREGATES
                + ", count(DISTINCT a.task_id) FROM model_call_attempts a"
                + conditions);
    bindWindow(totals, start, end, excluded);
    Object[] row = (Object[]) totals.getSingleResult();
    Map<String, Object> summary = summaryItem(row);
    summary.put("task_count", ((Number) row[8]).longValue());

    // 分桶粒度只可能是这两个字面量，直接内联 —— 用绑定参数会让 date_trunc 的重载解析
    // 在 unknown 类型上打转。
    String bucketFormat = monthly ? "YYYY-MM" : "YYYY-MM-DD";
    Query series =
        em.createNativeQuery(
            "SELECT to_char(date_trunc('"
                + granularity
                + "', timezone('Asia/Shanghai', a.created_at)), '"
                + bucketFormat
                + "'), count(*), coalesce(sum(a.input_tokens), 0),"
                + " coalesce(sum(a.output_tokens), 0), sum(a.cost_micros)"
                + " FROM model_call_attempts a"
                + conditions
                + " GROUP BY 1 ORDER BY 1");
    bindWindow(series, start, end, excluded);
    Map<String, Object[]> found = new LinkedHashMap<>();
    for (Object raw : series.getResultList()) {
      Object[] bucket = (Object[]) raw;
      found.put((String) bucket[0], bucket);
    }
    // 空桶也要补 0，否则趋势图会在没有调用的日子断开。
    List<Map<String, Object>> trend = new ArrayList<>();
    for (String label : bucketLabels(start, end, granularity)) {
      Object[] bucket = found.get(label);
      Map<String, Object> item = new LinkedHashMap<>();
      item.put("bucket", label);
      item.put("calls", bucket == null ? 0L : ((Number) bucket[1]).longValue());
      item.put("input_tokens", bucket == null ? 0L : ((Number) bucket[2]).longValue());
      item.put("output_tokens", bucket == null ? 0L : ((Number) bucket[3]).longValue());
      // 没有调用的日子补 0；有调用但全部未定价时**留空**，与 Python 的
      // `found[label].cost_micros if label in found else 0` 一致 —— 补 0 会把
      // 「那天花了多少还不知道」说成「那天没花钱」。
      // 三元表达式的两个分支必须都是 Long：写成 `0L : number(...)` 会触发拆箱，
      // 未定价那天的 null 直接变成 NPE。
      item.put("cost_micros", bucket == null ? Long.valueOf(0L) : number(bucket[4]));
      trend.add(item);
    }

    List<Map<String, Object>> byPurpose = new ArrayList<>();
    Query purposes = purposeQuery(conditions, excluded, null);
    bindWindow(purposes, start, end, excluded);
    for (Object raw : purposes.getResultList()) {
      Object[] purposeRow = (Object[]) raw;
      Map<String, Object> item = new LinkedHashMap<>();
      item.put("purpose", purposeRow[0]);
      item.put("label", purposeLabel(purposeRow[0]));
      item.putAll(purposeItem(purposeRow));
      byPurpose.add(item);
    }

    List<Map<String, Object>> byModel = new ArrayList<>();
    for (Object raw : modelQuery(conditions, start, end, excluded).getResultList()) {
      byModel.add(modelItem((Object[]) raw));
    }

    Map<String, Object> body = new LinkedHashMap<>();
    body.put("window", window);
    body.put("include_tests", includeTests);
    body.put("window_start", shanghaiIso(start));
    body.put("window_end", shanghaiIso(end));
    body.put("series_granularity", granularity);
    body.put("summary", summary);
    body.put("series", trend);
    body.put("by_purpose", byPurpose);
    body.put("by_model", byModel);
    return body;
  }

  /** 按模型的用量；模型条目或提供方被删掉时给固定文案并留空单价。 */
  private Query modelQuery(String conditions, Instant start, Instant end, List<String> excluded) {
    Query query =
        em.createNativeQuery(
            "SELECT m.id::text, pv.display_name, a.model,"
                + AGGREGATES
                + ", m.input_price_per_mtok_micros, m.output_price_per_mtok_micros"
                + " FROM model_call_attempts a"
                + " LEFT JOIN model_provider_models m ON m.provider_id = a.provider_id"
                + " AND m.model_id = a.model"
                + " LEFT JOIN model_providers pv ON pv.id = a.provider_id"
                + conditions
                + " GROUP BY m.id, pv.display_name, a.model, m.input_price_per_mtok_micros,"
                + " m.output_price_per_mtok_micros"
                + " ORDER BY coalesce(sum(a.token_usage), 0) DESC, a.model");
    bindWindow(query, start, end, excluded);
    return query;
  }

  /** 按模型小计的一行。 */
  private static Map<String, Object> modelItem(Object[] row) {
    Map<String, Object> item = new LinkedHashMap<>();
    item.put("provider_model_id", row[0]);
    item.put("provider_name", row[1] == null ? DELETED_PROVIDER_NAME : row[1]);
    item.put("model", row[2]);
    item.put("calls", ((Number) row[3]).longValue());
    item.put("input_tokens", ((Number) row[7]).longValue());
    item.put("output_tokens", ((Number) row[8]).longValue());
    item.put("total_tokens", ((Number) row[9]).longValue());
    item.put("cost_micros", number(row[10]));
    item.put("unknown_usage_calls", ((Number) row[5]).longValue());
    item.put("unpriced_calls", ((Number) row[6]).longValue());
    item.put("input_price", price(row[11]));
    item.put("output_price", price(row[12]));
    return item;
  }

  /** 单价按十进制人民币字符串回显；没有定价条目时留空。 */
  private static String price(Object value) {
    return value == null ? null : MicrosPrice.format(((Number) value).intValue());
  }

  /** 按北京自然日（或自然月）补齐空桶标签，保证趋势图没有断点。 */
  private static List<String> bucketLabels(Instant start, Instant end, String granularity) {
    ZonedDateTime cursor = start.atZone(SHANGHAI);
    ZonedDateTime last = end.atZone(SHANGHAI);
    List<String> labels = new ArrayList<>();
    if ("month".equals(granularity)) {
      cursor = cursor.withDayOfMonth(1);
      while (!cursor.isAfter(last)) {
        labels.add(cursor.format(DateTimeFormatter.ofPattern("uuuu-MM")));
        cursor = cursor.plusMonths(1);
      }
      return labels;
    }
    cursor = cursor.toLocalDate().atStartOfDay(SHANGHAI);
    while (!cursor.isAfter(last)) {
      labels.add(cursor.format(DateTimeFormatter.ofPattern("uuuu-MM-dd")));
      cursor = cursor.plusDays(1);
    }
    return labels;
  }

  /**
   * 时间戳按北京时区输出 Python {@code isoformat()} 形状。
   *
   * <p>{@code window_start} / {@code window_end} 是这条路由里唯一带 {@code +08:00} 的字段， 微秒非零时补满六位。
   */
  private static String shanghaiIso(Instant moment) {
    ZonedDateTime local = moment.atZone(SHANGHAI);
    String text = local.format(DateTimeFormatter.ofPattern("uuuu-MM-dd'T'HH:mm:ss"));
    if (local.getNano() != 0) {
      text += String.format(Locale.ROOT, ".%06d", local.getNano() / 1000);
    }
    return text + local.format(DateTimeFormatter.ofPattern("xxx"));
  }

  /**
   * 查询参数不合法。
   *
   * <p>这些参数在 Python 侧由 FastAPI 的 {@code Query(ge=...)} 与 {@code Literal[...]} 在进入业务函数前 拦下，响应是 422
   * 加一条 Pydantic 明细。这里保留同样的 type/field/msg，由 ApiErrors 拼回同一形状， 免得前端要区分两种校验错误。
   */
  public static final class InvalidUsageQuery extends RuntimeException {
    private final transient String type;
    private final transient String field;
    private final transient String message;
    private final transient Object input;

    /** 记录一条 Pydantic 风格的校验失败。 */
    public InvalidUsageQuery(String type, String field, String message, Object input) {
      super(field + ": " + message);
      this.type = type;
      this.field = field;
      this.message = message;
      this.input = input;
    }

    /** Pydantic 错误类型，例如 {@code literal_error}。 */
    public String type() {
      return type;
    }

    /** 出错的查询参数名。 */
    public String field() {
      return field;
    }

    /** 面向调用方的英文说明，与 Python 逐字一致。 */
    public String message() {
      return message;
    }

    /** 调用方实际传入的值。 */
    public Object input() {
      return input;
    }
  }

  /** 管理员限制：与 Python {@code require_admin} 同码同消息。 */
  private static void requireAdmin() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    String role =
        authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id
            ? id.role()
            : "admin";
    if (!"admin".equals(role)) throw new ModelProviderWriteService.AdminRequired();
  }
}
