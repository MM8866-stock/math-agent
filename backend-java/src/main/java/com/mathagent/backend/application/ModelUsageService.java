/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ModelUsageService.java）。
 */
package com.mathagent.backend.application;

import com.mathagent.backend.security.JwtIdentity;
import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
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
    // 查询预算：与 Python 的 statement_timeout 同一口径，避免慢查询拖住请求。
    em.createNativeQuery("SELECT set_config('statement_timeout', '5000ms', true)")
        .getSingleResult();

    List<String> excluded = excludedOperations(includeTests);
    Instant end = Instant.now().truncatedTo(ChronoUnit.SECONDS);
    Instant start = windowStart(window, end, excluded);
    String where =
        " FROM model_call_attempts a LEFT JOIN import_jobs j ON j.id = a.task_id"
            + " LEFT JOIN papers p ON p.id = j.paper_id"
            + " WHERE a.task_id IS NOT NULL AND a.created_at >= :start AND a.created_at < :end"
            + operationFilter(excluded);
    Query count =
        em.createNativeQuery(
            "SELECT count(*) FROM (SELECT a.task_id"
                + where
                + " GROUP BY a.task_id, j.status, p.source_title, p.paper_title, j.source_url) t");
    bindWindow(count, start, end, excluded);
    long total = ((Number) count.getSingleResult()).longValue();

    Query query =
        em.createNativeQuery(
            "SELECT a.task_id::text,"
                + " count(*),"
                + " count(*) FILTER (WHERE a.status <> 'succeeded'),"
                + " count(*) FILTER (WHERE a.token_usage IS NULL),"
                + " coalesce(sum(a.input_tokens), 0),"
                + " coalesce(sum(a.output_tokens), 0),"
                + " coalesce(sum(a.token_usage), 0),"
                + " sum(a.cost_micros),"
                + " min(a.created_at), max(a.created_at),"
                + " j.status::text, p.source_title, p.paper_title, j.source_url"
                + where
                + " GROUP BY a.task_id, j.status, p.source_title, p.paper_title, j.source_url"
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
    String status = (String) row[10];
    boolean exists = status != null;
    String sourceTitle = (String) row[11];
    String paperTitle = (String) row[12];
    String sourceUrl = (String) row[13];
    Map<String, Object> item = new LinkedHashMap<>();
    item.put("task_id", row[0]);
    item.put(
        "title", exists ? firstNonBlank(sourceTitle, paperTitle, sourceUrl) : DELETED_TASK_TITLE);
    item.put("task_exists", exists);
    item.put("status", status);
    item.put("calls", ((Number) row[1]).longValue());
    item.put("failed_calls", ((Number) row[2]).longValue());
    item.put("input_tokens", ((Number) row[4]).longValue());
    item.put("output_tokens", ((Number) row[5]).longValue());
    item.put("total_tokens", ((Number) row[6]).longValue());
    // 费用不补 0：全部未定价时留空，界面才能如实显示「未定价」而不是 0 元。
    item.put("cost_micros", row[7] == null ? null : ((Number) row[7]).longValue());
    item.put("unknown_usage_calls", ((Number) row[3]).longValue());
    item.put("first_call_at", iso(row[8]));
    item.put("last_call_at", iso(row[9]));
    return item;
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
    Query query =
        em.createNativeQuery(
            "SELECT min(a.created_at) FROM model_call_attempts a WHERE a.task_id IS NOT NULL"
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
