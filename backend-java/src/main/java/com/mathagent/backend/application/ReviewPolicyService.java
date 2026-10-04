/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ReviewPolicyService.java）。
 */
package com.mathagent.backend.application;

import com.mathagent.backend.api.ReviewPolicyDto;
import com.mathagent.backend.domain.AuditChanges;
import com.mathagent.backend.persistence.QuestionEditQueries;
import com.mathagent.backend.persistence.ReviewPolicyQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.math.BigDecimal;
import java.math.BigInteger;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 全局审核策略的版本化读写，对照 Python {@code app/services/settings/review_policy.py}。
 *
 * <p>策略只追加版本：更新即「退休当前行 + 插入新行 + 审计」，历史行永不删除，version 也不回退。 GET 可能惰性创建默认策略，因此**不能**标成只读事务。
 *
 * <p>锁顺序与 Python 一致：用途控制锁 → 策略 advisory 锁 → 当前行锁；三者的顺序不能由 Java 单方面调整。
 */
@Service
public class ReviewPolicyService {
  /** 六个策略字段，顺序与 Python {@code ReviewPolicyValues} 一致。 */
  private static final List<String> FIELDS = ReviewPolicyQueries.FIELDS;

  /** 默认策略值，与 Python {@code DEFAULT_REVIEW_POLICY} 逐位一致。 */
  private static final List<BigDecimal> DEFAULT_RATIOS =
      List.of(
          new BigDecimal("0.9500"),
          new BigDecimal("0.8000"),
          new BigDecimal("0.1000"),
          new BigDecimal("0.9200"),
          new BigDecimal("0.9800"));

  /** 阈值取值：auto_approve_enabled 加五个比例，顺序同 FIELDS 去掉首个。 */
  private record Values(boolean autoApproveEnabled, List<BigDecimal> ratios) {}

  private static final Values DEFAULT = new Values(true, DEFAULT_RATIOS);

  /** 临时红灯探针：置真时只回一个固定响应、不写任何策略行，用于证明 ReviewPolicyIT 依赖真实写行为。 */
  static boolean RED_PROBE = false;

  /** 探针用的固定响应（默认策略值、version=1）。 */
  private static ReviewPolicyDto probeResponse() {
    return ReviewPolicyDto.of(1, DEFAULT.autoApproveEnabled(), DEFAULT.ratios());
  }

  private final ReviewPolicyQueries policies;
  private final QuestionEditQueries edits;

  /** 注入策略写路径与用途控制锁（与 Python 共用同一把用途锁）。 */
  public ReviewPolicyService(ReviewPolicyQueries policies, QuestionEditQueries edits) {
    this.policies = policies;
    this.edits = edits;
  }

  /** GET：返回当前策略；不存在时加锁创建默认版本。 */
  @Transactional
  public ReviewPolicyDto getOrCreate() {
    requireAdmin();
    ReviewPolicyQueries.Current current = policies.current();
    if (current != null)
      return ReviewPolicyDto.of(current.version(), current.autoApproveEnabled(), current.ratios());
    policies.lockScope();
    current = policies.lockCurrent();
    if (current != null)
      return ReviewPolicyDto.of(current.version(), current.autoApproveEnabled(), current.ratios());
    return createDefault();
  }

  /** PUT：按请求内容创建新版本。 */
  @Transactional
  public ReviewPolicyDto update(Map<String, Object> body) {
    requireAdmin();
    int version = requiredVersion(body);
    rejectUnknownFields(body);
    return createVersion(version, parseValues(body), "review_policy.updated");
  }

  /** POST restore-defaults：校验 version 后写入默认值的新版本。 */
  @Transactional
  public ReviewPolicyDto restoreDefaults(Map<String, Object> body) {
    requireAdmin();
    int version = requiredVersion(body);
    rejectUnknownFields(body);
    return createVersion(version, DEFAULT, "review_policy.defaults_restored");
  }

  /** 创建默认策略（version=1）并写创建审计。 */
  private ReviewPolicyDto createDefault() {
    UUID id = policies.insert(1, DEFAULT.autoApproveEnabled(), DEFAULT.ratios(), actor().userId());
    policies.appendAudit(
        id,
        "review_policy.created",
        actor().userId(),
        actor().role(),
        AuditChanges.encode(buildChanges(null, valuesOf(DEFAULT))),
        1);
    return ReviewPolicyDto.of(1, DEFAULT.autoApproveEnabled(), DEFAULT.ratios());
  }

  /** 退休当前版本并写入新版本；version 不一致时按 Python 的形状抛 409。 */
  private ReviewPolicyDto createVersion(int expected, Values values, String action) {
    if (!edits.lockPurpose()) throw new QuestionEditService.ConfigUnavailable();
    policies.lockScope();
    ReviewPolicyQueries.Current current = policies.lockCurrent();
    if (current == null) {
      createDefault();
      current = policies.lockCurrent();
    }
    if (current.version() != expected) throw new ReviewPolicyVersionConflict(current.version());

    Map<String, Object> oldValues = valuesOf(current.autoApproveEnabled(), current.ratios());
    policies.retire(current.id());
    int version = current.version() + 1;
    UUID id =
        policies.insert(version, values.autoApproveEnabled(), values.ratios(), actor().userId());
    policies.appendAudit(
        id,
        action,
        actor().userId(),
        actor().role(),
        AuditChanges.encode(buildChanges(oldValues, valuesOf(values))),
        version);
    return ReviewPolicyDto.of(version, values.autoApproveEnabled(), values.ratios());
  }

  /** 对照 Python {@code build_changes}：逐字段给出 old/new，未变化的不出现，缺失一侧为 null。 */
  private static Map<String, Object> buildChanges(
      Map<String, Object> old, Map<String, Object> updated) {
    Map<String, Object> changes = new LinkedHashMap<>();
    for (String field : new java.util.TreeSet<>(union(old, updated))) {
      Object oldValue = old == null ? null : old.get(field);
      Object newValue = updated == null ? null : updated.get(field);
      if (java.util.Objects.equals(oldValue, newValue)) continue;
      Map<String, Object> change = new LinkedHashMap<>();
      change.put("old", oldValue);
      change.put("new", newValue);
      changes.put(field, change);
    }
    return changes;
  }

  private static Set<String> union(Map<String, Object> old, Map<String, Object> updated) {
    Set<String> fields = new java.util.LinkedHashSet<>();
    if (old != null) fields.addAll(old.keySet());
    if (updated != null) fields.addAll(updated.keySet());
    return fields;
  }

  /** 把策略值转成 Python {@code _policy_values} 的形状：布尔原样、比例取 float。 */
  private static Map<String, Object> valuesOf(boolean enabled, List<BigDecimal> ratios) {
    Map<String, Object> values = new LinkedHashMap<>();
    values.put("auto_approve_enabled", enabled);
    for (int index = 0; index < ratios.size(); index++) {
      values.put(FIELDS.get(index + 1), ratios.get(index).doubleValue());
    }
    return values;
  }

  private static Map<String, Object> valuesOf(Values values) {
    return valuesOf(values.autoApproveEnabled(), values.ratios());
  }

  /** version 在 Python 侧是 {@code strict=True} 的整数：只接受整数，不做字符串或浮点转换。 */
  private static int requiredVersion(Map<String, Object> body) {
    if (!body.containsKey("version")) {
      throw new ReviewPolicyValidation("missing", "version", "Field required", null);
    }
    Object raw = body.get("version");
    if (!(raw instanceof Integer) && !(raw instanceof Long)) {
      throw new ReviewPolicyValidation(
          "int_type", "version", "Input should be a valid integer", raw);
    }
    int version = ((Number) raw).intValue();
    if (version < 1) {
      throw new ReviewPolicyValidation(
          "greater_than_equal", "version", "Input should be greater than or equal to 1", raw);
    }
    return version;
  }

  /** 与 Pydantic {@code extra="forbid"} 一致：只允许 version 与六个策略字段。 */
  private static void rejectUnknownFields(Map<String, Object> body) {
    for (String key : body.keySet()) {
      if (!"version".equals(key) && !FIELDS.contains(key)) {
        throw new ReviewPolicyValidation(
            "extra_forbidden", key, "Extra inputs are not permitted", body.get(key));
      }
    }
  }

  /** 解析六个策略字段并跑阈值顺序校验；缺失字段按 Python 的「必填」语义拒绝。 */
  private static Values parseValues(Map<String, Object> body) {
    for (String field : FIELDS) {
      if (!body.containsKey(field)) {
        throw new ReviewPolicyValidation("missing", field, "Field required", null);
      }
    }
    if (!(body.get("auto_approve_enabled") instanceof Boolean enabled)) {
      throw new ReviewPolicyValidation(
          "bool_type",
          "auto_approve_enabled",
          "Input should be a valid boolean",
          body.get("auto_approve_enabled"));
    }
    List<BigDecimal> ratios = new ArrayList<>();
    for (int index = 1; index < FIELDS.size(); index++) {
      ratios.add(parseRatio(FIELDS.get(index), body.get(FIELDS.get(index))));
    }
    if (ratios.get(0).compareTo(ratios.get(1)) <= 0) {
      throw new ReviewPolicyValidation(
          "value_error",
          null,
          "Value error, auto_approve_min_confidence must exceed provisional_min_confidence",
          null);
    }
    if (ratios.get(4).compareTo(ratios.get(3)) <= 0) {
      throw new ReviewPolicyValidation(
          "value_error",
          null,
          "Value error, auto_duplicate_threshold must exceed similar_candidate_threshold",
          null);
    }
    return new Values(enabled, List.copyOf(ratios));
  }

  /**
   * 单个比例字段的校验，对照 Python 的 {@code _validate_ratio_input} 与 {@code PolicyRatio} 约束。
   *
   * <p>布尔与字符串都被显式拒绝（字符串不是合法输入），比例区间 0–1，且最多 5 位有效数字、4 位小数。
   */
  private static BigDecimal parseRatio(String field, Object raw) {
    if (raw instanceof Boolean) {
      throw new ReviewPolicyValidation(
          "value_error",
          field,
          "Value error, boolean values are not valid review policy ratios",
          raw);
    }
    BigDecimal value;
    if (raw instanceof Double || raw instanceof Float) {
      double number = ((Number) raw).doubleValue();
      if (!Double.isFinite(number)) {
        throw new ReviewPolicyValidation(
            "value_error", field, "Value error, non-finite-number", raw);
      }
      value = new BigDecimal(Double.toString(number));
    } else if (raw instanceof Integer || raw instanceof Long || raw instanceof BigInteger) {
      value = new BigDecimal(raw.toString());
    } else if (raw instanceof String) {
      throw new ReviewPolicyValidation(
          "value_error",
          field,
          "Value error, string values are not valid review policy ratios",
          raw);
    } else {
      throw new ReviewPolicyValidation(
          "decimal_type", field, "Input should be a valid decimal", raw);
    }
    if (value.compareTo(BigDecimal.ZERO) < 0) {
      throw new ReviewPolicyValidation(
          "greater_than_equal", field, "Input should be greater than or equal to 0", raw);
    }
    if (value.compareTo(BigDecimal.ONE) > 0) {
      throw new ReviewPolicyValidation(
          "less_than_equal", field, "Input should be less than or equal to 1", raw);
    }
    if (value.precision() > 5) {
      throw new ReviewPolicyValidation(
          "decimal_max_digits",
          field,
          "Decimal input should have no more than 5 digits in total",
          raw);
    }
    if (value.scale() > 4) {
      throw new ReviewPolicyValidation(
          "decimal_places", field, "Decimal input should have no more than 4 decimal places", raw);
    }
    return value;
  }

  /**
   * 要求管理员：判定放在服务层而不是 Spring 的角色匹配器，因为后者返回 {@code ACCESS_DENIED}， 而 Python 的 {@code require_admin}
   * 返回 403 {@code PERMISSION_DENIED}「Administrator permission required」。
   */
  private static void requireAdmin() {
    if (!"admin".equals(actor().role())) throw new AdminRequired();
  }

  /** 非管理员访问管理员入口：与 Python {@code require_admin} 同码同消息。 */
  public static final class AdminRequired extends RuntimeException {}

  /** 取当前请求身份；路由由 SecurityConfig 限定为已认证。 */
  private static JwtIdentity.Identity actor() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id)
      return id;
    return new JwtIdentity.Identity(null, "admin");
  }

  /** 版本不一致：与 Python 同码同消息，并带上 details.current_version。 */
  public static final class ReviewPolicyVersionConflict extends RuntimeException {
    private final int currentVersion;

    /** 记录库中的当前版本，供错误 details 使用。 */
    public ReviewPolicyVersionConflict(int currentVersion) {
      super("Review policy version conflict");
      this.currentVersion = currentVersion;
    }

    /** 库中的当前版本。 */
    public int currentVersion() {
      return currentVersion;
    }
  }

  /** 请求体校验失败；错误形状由 ApiErrors 按 Pydantic 风格写出。 */
  public static final class ReviewPolicyValidation extends RuntimeException {
    private final String type;
    private final String field;
    private final String message;
    private final Object input;

    /** 记录单条校验错误的类型、字段、消息与原始输入；field 为 null 时 loc 只有 body。 */
    public ReviewPolicyValidation(String type, String field, String message, Object input) {
      super(message);
      this.type = type;
      this.field = field;
      this.message = message;
      this.input = input;
    }

    /** Pydantic 错误类型。 */
    public String type() {
      return type;
    }

    /** 出错字段名；模型级错误为 null。 */
    public String field() {
      return field;
    }

    /** 面向调用方的消息。 */
    public String message() {
      return message;
    }

    /** 触发错误的原始输入。 */
    public Object input() {
      return input;
    }
  }
}
