/** 模块职责：独立流程策略的管理员读取与版本化局部更新；不读取或改写模型绑定。 */
package com.mathagent.backend.application;

import com.mathagent.backend.api.ProcessPolicyDto;
import com.mathagent.backend.domain.AuditChanges;
import com.mathagent.backend.persistence.ProcessPolicyQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.math.BigInteger;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class ProcessPolicyService {
  /** Python CHAT_CHANNEL_PURPOSES 顺序决定共享咨询锁；不是模型绑定已迁移用途清单。 */
  public static final List<String> PURPOSES =
      List.of(
          "question_split",
          "question_layout",
          "question_extract_vision",
          "question_extract_text",
          "question_recognize_independent",
          "question_recognition_compare",
          "question_recognition_recheck",
          "metadata_analyze",
          "metadata_review");

  private static final List<String> FIELDS =
      List.of(
          "temperature",
          "top_p",
          "timeout_seconds",
          "max_attempts",
          "max_input_chars",
          "response_format",
          "prompt_version");
  private final ProcessPolicyQueries policies;

  public ProcessPolicyService(ProcessPolicyQueries policies) {
    this.policies = policies;
  }

  @Transactional(readOnly = true)
  public List<ProcessPolicyDto> list() {
    requireAdmin();
    var rows = policies.currentRows();
    if (rows.size() != PURPOSES.size()
        || !rows.stream()
            .map(ProcessPolicyQueries.Current::purpose)
            .collect(Collectors.toSet())
            .equals(Set.copyOf(PURPOSES))) {
      throw new Unavailable("流程设置尚未完整初始化，请完成数据库迁移");
    }
    return rows.stream().map(ProcessPolicyService::dto).toList();
  }

  @Transactional(readOnly = true)
  public ProcessPolicyDto get(String purpose) {
    requireAdmin();
    requirePurpose(purpose);
    return dto(requirePolicy(policies.current(purpose)));
  }

  /** 按用途咨询锁 → 当前行锁 → 检查版本 → 验证合并值 → 退休/新增/审计，失败整体回滚。 */
  @Transactional
  public ProcessPolicyDto patch(String purpose, Map<String, Object> body) {
    var actor = requireAdmin();
    requirePurpose(purpose);
    int version = version(body);
    for (String field : body.keySet()) {
      if (!Set.of("version", "parameters").contains(field))
        throw new InvalidRequest("extra_forbidden", field, "Extra inputs are not permitted");
    }
    if (!(body.get("parameters") instanceof Map<?, ?> partial))
      throw new InvalidRequest("dict_type", "parameters", "Input should be a valid dictionary");
    policies.lockScope(6_210_040_000L + PURPOSES.indexOf(purpose));
    var current = requirePolicy(policies.lockCurrent(purpose));
    if (current.version() != version) throw new VersionConflict(current.version());
    Map<String, Object> merged = withoutOutputLimit(current.parameters());
    for (var entry : partial.entrySet()) {
      if (!(entry.getKey() instanceof String key)) throw new InvalidParameters();
      merged.put(key, entry.getValue());
    }
    var values = validate(purpose, merged);
    // 数字语义与 Python 一致，0 和 0.0 不因 JSON 数值表示不同制造新版本或虚假审计。
    var oldValues = validate(purpose, withoutOutputLimit(current.parameters()));
    var changes = AuditChanges.diff(oldValues, values);
    if (changes.isEmpty()) return dto(current);
    policies.retire(current.id());
    var updated =
        policies.insert(
            purpose,
            Math.addExact(current.version(), 1),
            values,
            current.initializationSource(),
            actor.userId());
    policies.appendAudit(
        updated.id(),
        actor.userId(),
        actor.role(),
        AuditChanges.encode(changes),
        purpose,
        updated.version());
    return dto(updated);
  }

  private static ProcessPolicyDto dto(ProcessPolicyQueries.Current row) {
    var fixed = fixedParameters(row.purpose());
    return new ProcessPolicyDto(
        row.purpose(),
        row.version(),
        Map.copyOf(withoutOutputLimit(row.parameters())),
        FIELDS.stream().filter(field -> !fixed.containsKey(field)).toList(),
        fixed,
        row.initializationSource(),
        row.createdAt());
  }

  private static Map<String, Object> fixedParameters(String purpose) {
    Map<String, Object> fixed = new LinkedHashMap<>();
    fixed.put("response_format", "json_object");
    fixed.put(
        "prompt_version",
        purpose.startsWith("metadata_")
            ? "metadata-v1"
            : purpose.equals("question_split") ? "split-v3" : "pipeline-defined");
    if (!"question_split".equals(purpose) && !purpose.startsWith("metadata_")) {
      fixed.put("temperature", 0.0);
      fixed.put("top_p", 1.0);
      fixed.put("max_attempts", 1);
    }
    return Map.copyOf(fixed);
  }

  /** 参数范围对应 Python process_policy.validate_parameters；固定字段可以原值回传，不能更改。 */
  private static Map<String, Object> validate(String purpose, Map<String, Object> values) {
    if (!values.keySet().equals(Set.copyOf(FIELDS))) throw new InvalidParameters();
    Map<String, Object> normalized = new LinkedHashMap<>();
    normalized.put("temperature", number(values.get("temperature"), 0, 2, true));
    normalized.put("top_p", number(values.get("top_p"), 0, 1, false));
    normalized.put("timeout_seconds", integer(values.get("timeout_seconds"), 5, 600));
    normalized.put("max_attempts", integer(values.get("max_attempts"), 1, 5));
    normalized.put("max_input_chars", integer(values.get("max_input_chars"), 1000, 200000));
    normalized.put("response_format", values.get("response_format"));
    normalized.put("prompt_version", values.get("prompt_version"));
    for (var fixed : fixedParameters(purpose).entrySet()) {
      if (!fixed.getValue().equals(normalized.get(fixed.getKey()))) throw new InvalidParameters();
    }
    return normalized;
  }

  private static int integer(Object value, int min, int max) {
    if (!(value instanceof Byte
        || value instanceof Short
        || value instanceof Integer
        || value instanceof Long
        || value instanceof BigInteger)) throw new InvalidParameters();
    BigInteger integer = new BigInteger(value.toString());
    if (integer.compareTo(BigInteger.valueOf(min)) < 0
        || integer.compareTo(BigInteger.valueOf(max)) > 0) throw new InvalidParameters();
    return integer.intValue();
  }

  private static Map<String, Object> withoutOutputLimit(Map<String, Object> values) {
    Map<String, Object> result = new LinkedHashMap<>(values);
    result.remove("max_output_tokens");
    return result;
  }

  private static double number(Object value, double min, double max, boolean inclusiveMin) {
    if (!(value instanceof Number number)) throw new InvalidParameters();
    double result = number.doubleValue();
    if (!Double.isFinite(result) || (inclusiveMin ? result < min : result <= min) || result > max)
      throw new InvalidParameters();
    return result;
  }

  private static int version(Map<String, Object> body) {
    if (body == null || !body.containsKey("version"))
      throw new InvalidRequest("missing", "version", "Field required");
    try {
      return integer(body.get("version"), 1, Integer.MAX_VALUE);
    } catch (InvalidParameters error) {
      throw new InvalidRequest("value_error", "version", "version must be a positive integer");
    }
  }

  private static void requirePurpose(String purpose) {
    if (!PURPOSES.contains(purpose)) throw new PurposeNotSupported();
  }

  private static ProcessPolicyQueries.Current requirePolicy(ProcessPolicyQueries.Current row) {
    if (row == null) throw new Unavailable("流程设置尚未初始化，请完成数据库迁移");
    return row;
  }

  private static JwtIdentity.Identity requireAdmin() {
    var authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication == null
        || !authentication.isAuthenticated()
        || !(authentication.getPrincipal() instanceof JwtIdentity.Identity actor)
        || actor.userId() == null
        || !"admin".equals(actor.role())) throw new ReviewPolicyService.AdminRequired();
    return actor;
  }

  public static final class VersionConflict extends RuntimeException {
    private final int currentVersion;

    public VersionConflict(int currentVersion) {
      this.currentVersion = currentVersion;
    }

    public int currentVersion() {
      return currentVersion;
    }
  }

  public static final class PurposeNotSupported extends RuntimeException {}

  public static final class Unavailable extends RuntimeException {
    public Unavailable(String message) {
      super(message);
    }
  }

  public static final class InvalidParameters extends RuntimeException {}

  public static final class InvalidRequest extends RuntimeException {
    private final String type;
    private final String field;

    public InvalidRequest(String type, String field, String message) {
      super(message);
      this.type = type;
      this.field = field;
    }

    public String type() {
      return type;
    }

    public String field() {
      return field;
    }
  }
}
