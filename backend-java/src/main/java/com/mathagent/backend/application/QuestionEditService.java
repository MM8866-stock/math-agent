/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/QuestionEditService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.api.QuestionDto;
import com.mathagent.backend.domain.AuditChanges;
import com.mathagent.backend.domain.ContentFingerprint;
import com.mathagent.backend.domain.QuestionFigures;
import com.mathagent.backend.persistence.QuestionEditQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 正式题版本化编辑事务，对照 Python {@code app/api/questions.py} 的 {@code patch_question} 与 {@code
 * app/services/questions/editing.py} 的 {@code update_question}。
 *
 * <p>顺序严格照搬 Python：**先做请求体校验（Pydantic 在进 handler 前整体校验，因此 422 优先于 503/404/409）**，再 「锁用途控制 → 锁题目行 →
 * 校验版本 → 校验配图产物 → 差量更新 → 失效旧向量 → 替换题图引用 → 审计 → flush」。提交由事务边界完成， controller 不在提交前返回成功。
 *
 * <p>内容字段（{@code question_type}、{@code stem_text}、{@code options_json}、{@code
 * formulas}）变化时重算内容指纹并删除 旧向量行；答案、解析与题图角色不属于向量内容，不触发失效。删除只是同步事实，重算任务属阶段 3。
 */
@Service
public class QuestionEditService {
  /** 可编辑字段，与 Python {@code QuestionPatch} 的字段集合一致；名称同时就是列名。 */
  private static final List<String> EDITABLE =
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
          "difficulty_label");

  /** 参与向量内容判定的字段；只有这些字段变化才重算指纹并删除旧向量。 */
  private static final Set<String> VECTOR_CONTENT_FIELDS =
      Set.of("question_type", "stem_text", "options_json", "formulas");

  /** 有 64 字符上限的文本字段，对应 Python 的 {@code Field(max_length=64)}。 */
  private static final Set<String> LIMITED_TEXT_FIELDS =
      Set.of("subject", "stage", "grade", "difficulty_label");

  /** 由字段级 after-validator 去空白并拒绝全空白的字段。 */
  private static final Set<String> STRIPPED_TEXT_FIELDS = Set.of("stem_text", "subject");

  /** 任意 JSON 值字段，不做类型约束。 */
  private static final Set<String> ANY_JSON_FIELDS =
      Set.of("options_json", "formulas", "knowledge_points");

  /** PG enum question_type_enum 的取值清单。 */
  private static final List<String> QUESTION_TYPES =
      List.of("choice", "fill_blank", "subjective", "proof", "unknown");

  private static final ObjectMapper JSON = new ObjectMapper();

  private final QuestionEditQueries edits;
  private final QuestionQueryService questions;

  /** 注入编辑写路径与题目读服务（后者复用详情投影）。 */
  public QuestionEditService(QuestionEditQueries edits, QuestionQueryService questions) {
    this.edits = edits;
    this.questions = questions;
  }

  /** 按乐观锁更新正式题并返回更新后的详情；向量失效事实只作同步记录。 */
  @Transactional
  public MutationResult<QuestionDto.Detail> update(UUID questionId, Map<String, Object> body) {
    int version = requiredVersion(body);
    rejectUnknownFields(body);
    boolean figuresProvided = body.containsKey("figures");
    List<Map<String, Object>> figures =
        figuresProvided ? QuestionFigures.normalize(JSON.valueToTree(body.get("figures"))) : null;
    Map<String, Object> submitted = new LinkedHashMap<>();
    for (String field : EDITABLE) {
      if (!body.containsKey(field)) continue;
      submitted.put(field, pydanticValue(field, body.get(field), figures));
    }

    if (!edits.lockPurpose()) throw new ConfigUnavailable();
    QuestionEditQueries.Locked locked = edits.lockRow(questionId);
    if (locked == null) throw new QuestionQueryService.QuestionNotFound();
    if (locked.version() != version) throw new QuestionVersionConflict();
    // 配图产物必须真实存在且是允许的图片产物；这一步在行锁之后，与 Python 的 validate_question_figures 一致。
    if (figuresProvided) requireArtifacts(figures);

    Map<String, Object> values = new LinkedHashMap<>();
    Map<String, Object> changes = new LinkedHashMap<>();
    for (String field : EDITABLE) {
      if (!submitted.containsKey(field)) continue;
      Object incoming = coerce(field, submitted.get(field));
      Object current = current(locked, field);
      if (!Objects.equals(current, incoming)) {
        Map<String, Object> change = new LinkedHashMap<>();
        change.put("old", current);
        change.put("new", incoming);
        changes.put(field, change);
        values.put(field, incoming);
      }
    }

    String effectiveType =
        values.containsKey("question_type")
            ? (String) values.get("question_type")
            : locked.questionType();
    Object effectiveOptions =
        values.containsKey("options_json") ? values.get("options_json") : locked.optionsJson();
    if ("choice".equals(effectiveType) && !truthy(effectiveOptions)) {
      throw new BusinessValidation("Choice questions require options");
    }

    boolean vectorContentChanged = !disjoint(changes.keySet(), VECTOR_CONTENT_FIELDS);
    if (vectorContentChanged) {
      // 指纹与其它列必须写在同一条 UPDATE 里，否则 version 会被递增两次。
      values.put(
          "content_fingerprint",
          ContentFingerprint.of(
              effectiveType,
              (String) effectiveValue(values, locked, "stem_text"),
              (JsonNode) effectiveValue(values, locked, "options_json"),
              (JsonNode) effectiveValue(values, locked, "formulas")));
      edits.deleteEmbeddings(questionId);
    }

    UUID actorUserId = identity().userId();
    // Python 无条件赋 updated_by；只有它真的变化时才构成脏字段并递增版本。
    UUID updatedBy =
        actorUserId != null && !actorUserId.equals(locked.updatedBy()) ? actorUserId : null;
    edits.applyUpdate(questionId, values, updatedBy);

    if (figuresProvided) edits.replaceFigures(questionId, figures);

    edits.appendAudit(
        questionId,
        actorUserId,
        identity().role(),
        changes.isEmpty() ? null : AuditChanges.encode(changes));

    return new MutationResult<>(questions.detail(questionId), vectorContentChanged);
  }

  /** 取当前请求身份；受保护入口由 SecurityConfig 保证存在身份。 */
  private static JwtIdentity.Identity identity() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id)
      return id;
    return new JwtIdentity.Identity(null, "user");
  }

  /** version 必填；按 Pydantic 的宽松规则接受数字串、整数浮点与布尔，再要求 >= 1。 */
  private static int requiredVersion(Map<String, Object> body) {
    if (!body.containsKey("version")) {
      throw new QuestionValidation("missing", "version", "Field required", null);
    }
    int version = laxInt("version", body.get("version"));
    if (version < 1) {
      throw new QuestionValidation(
          "greater_than_equal",
          "version",
          "Input should be greater than or equal to 1",
          body.get("version"));
    }
    return version;
  }

  /**
   * Pydantic v2 宽松整型：整数原样、布尔按 0/1、整数值浮点截断、可解析的数字串转换。
   *
   * <p>与 Python 一致地拒绝带小数部分的数字与不可解析的字符串，且错误类型区分 {@code int_parsing} 与 {@code int_from_float}。
   */
  private static int laxInt(String field, Object raw) {
    if (raw instanceof Integer value) return value;
    if (raw instanceof Long value) return Math.toIntExact(value);
    if (raw instanceof Boolean value) return value ? 1 : 0;
    if (raw instanceof Double || raw instanceof Float) {
      double value = ((Number) raw).doubleValue();
      if (value == Math.rint(value) && !Double.isInfinite(value)) return (int) value;
      throw new QuestionValidation(
          "int_from_float",
          field,
          "Input should be a valid integer, got a number with a fractional part",
          raw);
    }
    if (raw instanceof java.math.BigInteger value) return value.intValueExact();
    if (raw instanceof String text) {
      try {
        return Integer.parseInt(ContentFingerprint.stripPython(text));
      } catch (NumberFormatException error) {
        throw new QuestionValidation(
            "int_parsing",
            field,
            "Input should be a valid integer, unable to parse string as an integer",
            raw);
      }
    }
    throw new QuestionValidation("int_type", field, "Input should be a valid integer", raw);
  }

  /** 与 Pydantic {@code extra="forbid"} 一致：出现未知字段即拒绝。 */
  private static void rejectUnknownFields(Map<String, Object> body) {
    for (String key : body.keySet()) {
      if (!"version".equals(key) && !EDITABLE.contains(key)) {
        throw new QuestionValidation(
            "extra_forbidden", key, "Extra inputs are not permitted", body.get(key));
      }
    }
  }

  /**
   * Pydantic 层的字段校验与规范化：类型、长度、去空白与非空白。缺失表示不更新，显式 null 表示清空。
   *
   * <p>{@code question_type} 在这里只做字符串类型检查；枚举取值校验在加锁之后（对应 Python 的 {@code coerce_enum}，是 400 而不是
   * 422）。
   */
  private static Object pydanticValue(
      String field, Object value, List<Map<String, Object>> figures) {
    if ("figures".equals(field)) {
      return figures == null ? null : JSON.valueToTree(figures);
    }
    if (value == null) return null;
    if ("question_type".equals(field)) {
      if (!(value instanceof String)) {
        throw new QuestionValidation("string_type", field, "Input should be a valid string", value);
      }
      return value;
    }
    if ("difficulty_score".equals(field)) return laxInt(field, value);
    if (ANY_JSON_FIELDS.contains(field)) return JSON.valueToTree(value);
    if (!(value instanceof String text)) {
      throw new QuestionValidation("string_type", field, "Input should be a valid string", value);
    }
    if (LIMITED_TEXT_FIELDS.contains(field) && text.codePointCount(0, text.length()) > 64) {
      throw new QuestionValidation(
          "string_too_long", field, "String should have at most 64 characters", value);
    }
    if (STRIPPED_TEXT_FIELDS.contains(field)) {
      String stripped = ContentFingerprint.stripPython(text);
      if (stripped.isEmpty()) {
        throw new QuestionValidation(
            "value_error", field, "Value error, value must not be blank", value);
      }
      return stripped;
    }
    return text;
  }

  /** 加锁之后的业务侧转换：{@code question_type} 必须落在 PG enum 取值内，否则与 Python 同码同消息的 400。 */
  private static Object coerce(String field, Object value) {
    if (!"question_type".equals(field) || value == null) return value;
    String text = (String) value;
    if (!QUESTION_TYPES.contains(text)) {
      throw new BusinessValidation("Invalid question_type: " + pythonRepr(text));
    }
    return text;
  }

  /** 配图引用的产物必须在库中存在、是图片且满足产物类型规则；不满足时与 Python 同码同消息。 */
  private void requireArtifacts(List<Map<String, Object>> figures) {
    if (figures == null) return;
    Set<UUID> requested = new LinkedHashSet<>();
    for (Map<String, Object> figure : figures) {
      requested.add(UUID.fromString((String) figure.get("artifact_id")));
    }
    if (!edits.allowedArtifacts(requested).equals(requested)) {
      throw new BusinessValidation("Question figures must reference existing image artifacts");
    }
  }

  /** 该字段的有效值：请求里有就用请求值，否则用行锁快照里的当前值。 */
  private static Object effectiveValue(
      Map<String, Object> values, QuestionEditQueries.Locked locked, String field) {
    return values.containsKey(field) ? values.get(field) : current(locked, field);
  }

  /** 行锁快照里该字段的当前值。 */
  private static Object current(QuestionEditQueries.Locked locked, String field) {
    return switch (field) {
      case "question_type" -> locked.questionType();
      case "stem_text" -> locked.stemText();
      case "options_json" -> locked.optionsJson();
      case "answer_text" -> locked.answerText();
      case "solution_text" -> locked.solutionText();
      case "formulas" -> locked.formulas();
      case "figures" -> locked.figures();
      case "subject" -> locked.subject();
      case "stage" -> locked.stage();
      case "grade" -> locked.grade();
      case "knowledge_points" -> locked.knowledgePoints();
      case "difficulty_score" -> locked.difficultyScore();
      default -> locked.difficultyLabel();
    };
  }

  /** Python 对 JSONB 值的真假判定：null、空容器、空串、0 与 false 都是假。 */
  private static boolean truthy(Object value) {
    if (value == null) return false;
    if (value instanceof JsonNode node) {
      if (node.isNull()) return false;
      if (node.isArray() || node.isObject()) return node.size() > 0;
      if (node.isTextual()) return !node.asText().isEmpty();
      if (node.isBoolean()) return node.asBoolean();
      if (node.isNumber()) return node.asDouble() != 0.0;
      return true;
    }
    return true;
  }

  private static boolean disjoint(Set<String> left, Set<String> right) {
    Set<String> intersection = new LinkedHashSet<>(left);
    intersection.retainAll(right);
    return intersection.isEmpty();
  }

  /** Python {@code repr()} 的字符串形态，用于既有错误消息的逐字对齐。 */
  private static String pythonRepr(String value) {
    List<String> parts = new ArrayList<>();
    for (char item : value.toCharArray()) {
      if (item == '\'') parts.add("\\'");
      else if (item == '\\') parts.add("\\\\");
      else parts.add(String.valueOf(item));
    }
    return "'" + String.join("", parts) + "'";
  }

  /** 没有题目向量用途控制行：与 Python {@code CONFIG_UNAVAILABLE} 同码同消息。 */
  public static final class ConfigUnavailable extends RuntimeException {}

  /** 版本不一致：与 Python {@code assert_version} 的码与消息一致。 */
  public static final class QuestionVersionConflict extends RuntimeException {}

  /** 业务校验失败（400 VALIDATION_ERROR），消息逐字来自 Python 的抛出点。 */
  public static final class BusinessValidation extends RuntimeException {
    /** 记录面向调用方的消息。 */
    public BusinessValidation(String message) {
      super(message);
    }
  }

  /** 请求体校验失败；错误形状由 ApiErrors 按 Pydantic 风格写出。 */
  public static final class QuestionValidation extends RuntimeException {
    private final String type;
    private final String field;
    private final String message;
    private final Object input;

    /** 记录单条校验错误的类型、字段、消息与原始输入。 */
    public QuestionValidation(String type, String field, String message, Object input) {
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

    /** 出错字段名。 */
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
