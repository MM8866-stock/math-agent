/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/domain/QuestionFigures.java）。
 */
package com.mathagent.backend.domain;

import com.fasterxml.jackson.databind.JsonNode;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.UUID;

/**
 * 题目配图引用的请求校验，对照 Python {@code app/schemas/figures.py} 的 {@code QuestionFigure} 与 {@code
 * app/services/questions/figure_references.py} 的 {@code normalize_question_figures}。
 *
 * <p>「role 缺失」与「role 显式为 null」是两种不同输入，规范化后必须保持区别：前者不带 role 键，后者带 null。 这是响应投影与后续读取期 role
 * 推断的输入前提，不能合并。
 */
public final class QuestionFigures {
  private QuestionFigures() {}

  /** 合法角色集合，对应 Python 的 {@code Literal["stem", "solution"]}。 */
  private static final Set<String> ROLES = new LinkedHashSet<>(List.of("stem", "solution"));

  /** path 的长度上限，对应 Python {@code Field(max_length=2048)}。 */
  private static final int MAX_PATH_LENGTH = 2048;

  private static final Set<String> KEYS = Set.of("artifact_id", "path", "role");

  /** 请求体里的配图项校验失败：形状与 FastAPI 的 422 明细一致。 */
  public static final class Invalid extends RuntimeException {
    private final String type;
    private final List<Object> location;
    private final String message;
    private final Object input;

    /** 记录 Pydantic 风格的错误类型、完整 loc、消息与原始输入。 */
    public Invalid(String type, List<Object> location, String message, Object input) {
      super(message);
      this.type = type;
      this.location = List.copyOf(location);
      this.message = message;
      this.input = input;
    }

    /** Pydantic 错误类型。 */
    public String type() {
      return type;
    }

    /** 完整 loc，例如 {@code ["body", "figures", 0, "path"]}。 */
    public List<Object> location() {
      return location;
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

  /**
   * 规范化请求里的配图列表。
   *
   * <p>返回 {@code null} 表示 Python 的 {@code normalized or None}（值为 null 或空列表）；每个元素是 {@code
   * artifact_id}/{@code path}，并在角色存在时附带 {@code role}。
   */
  public static List<Map<String, Object>> normalize(JsonNode value) {
    if (value == null || value.isNull()) return null;
    if (!value.isArray()) {
      throw new Invalid(
          "list_type",
          List.of("body", "figures"),
          "Input should be a valid list",
          nodeValue(value));
    }
    List<Map<String, Object>> normalized = new ArrayList<>();
    for (int index = 0; index < value.size(); index++) {
      JsonNode item = value.get(index);
      if (!item.isObject()) {
        throw new Invalid(
            "model_type",
            List.of("body", "figures", index),
            "Input should be a valid dictionary or instance of QuestionFigure",
            nodeValue(item));
      }
      rejectUnknownKeys(item, index);
      String artifactId = artifactId(item, index);
      String path = path(item, index);
      Map<String, Object> entry = new LinkedHashMap<>();
      entry.put("artifact_id", artifactId);
      entry.put("path", path);
      if (item.has("role") && !item.get("role").isNull()) {
        entry.put("role", literal(item.get("role"), index));
      } else if (item.has("role")) {
        entry.put("role", null);
      }
      normalized.add(entry);
    }
    return normalized.isEmpty() ? null : normalized;
  }

  /** 与 Pydantic {@code extra="forbid"} 一致：出现未知键即拒绝。 */
  private static void rejectUnknownKeys(JsonNode item, int index) {
    TreeMap<String, JsonNode> sorted = new TreeMap<>();
    item.fields().forEachRemaining(entry -> sorted.put(entry.getKey(), entry.getValue()));
    for (Map.Entry<String, JsonNode> entry : sorted.entrySet()) {
      if (!KEYS.contains(entry.getKey())) {
        throw new Invalid(
            "extra_forbidden",
            List.of("body", "figures", index, entry.getKey()),
            "Extra inputs are not permitted",
            nodeValue(entry.getValue()));
      }
    }
  }

  /** artifact_id 必填且必须是合法 UUID 文本。 */
  private static String artifactId(JsonNode item, int index) {
    if (!item.has("artifact_id")) {
      throw new Invalid(
          "missing", List.of("body", "figures", index, "artifact_id"), "Field required", null);
    }
    JsonNode raw = item.get("artifact_id");
    if (!raw.isTextual()) {
      throw new Invalid(
          "string_type",
          List.of("body", "figures", index, "artifact_id"),
          "Input should be a valid string",
          nodeValue(raw));
    }
    try {
      return PydanticUuid.parse(raw.asText()).toString();
    } catch (PydanticUuid.Invalid error) {
      throw new Invalid(
          "uuid_parsing",
          List.of("body", "figures", index, "artifact_id"),
          "Input should be a valid UUID, " + error.reason(),
          raw.asText());
    }
  }

  /** path 必填、长度受限于原始值，去空白后不允许为空。 */
  private static String path(JsonNode item, int index) {
    if (!item.has("path")) {
      throw new Invalid(
          "missing", List.of("body", "figures", index, "path"), "Field required", null);
    }
    JsonNode raw = item.get("path");
    if (!raw.isTextual()) {
      throw new Invalid(
          "string_type",
          List.of("body", "figures", index, "path"),
          "Input should be a valid string",
          nodeValue(raw));
    }
    String text = raw.asText();
    // 长度约束在去空白之前生效，与 Pydantic 的 after-validator 顺序一致；按码点计数与 Python len() 对齐。
    int length = text.codePointCount(0, text.length());
    if (length < 1) {
      throw new Invalid(
          "string_too_short",
          List.of("body", "figures", index, "path"),
          "String should have at least 1 character",
          text);
    }
    if (length > MAX_PATH_LENGTH) {
      throw new Invalid(
          "string_too_long",
          List.of("body", "figures", index, "path"),
          "String should have at most " + MAX_PATH_LENGTH + " characters",
          text);
    }
    String stripped = ContentFingerprint.stripPython(text);
    if (stripped.isEmpty()) {
      throw new Invalid(
          "value_error",
          List.of("body", "figures", index, "path"),
          "Value error, path must not be blank",
          text);
    }
    return stripped;
  }

  /** role 只接受 stem/solution；显式 null 由调用方单独保留。 */
  private static String literal(JsonNode raw, int index) {
    if (!raw.isTextual() || !ROLES.contains(raw.asText())) {
      throw new Invalid(
          "literal_error",
          List.of("body", "figures", index, "role"),
          "Input should be 'stem' or 'solution'",
          nodeValue(raw));
    }
    return raw.asText();
  }

  /** 把 JSON 节点还原成 Java 值，用于 422 明细里的 input 字段。 */
  private static Object nodeValue(JsonNode node) {
    if (node == null || node.isNull()) return null;
    if (node.isTextual()) return node.asText();
    if (node.isBoolean()) return node.asBoolean();
    if (node.isIntegralNumber()) return node.asLong();
    if (node.isNumber()) return node.asDouble();
    return node;
  }

  /** 供持久层复用的产物校验：只接受图片产物，且 question_figure 必须带完整来源元数据。 */
  public static boolean artifactAllowed(
      String artifactType, String mimeType, JsonNode metadata, UUID rowJobId, UUID importJobId) {
    if (mimeType == null || !mimeType.startsWith("image/")) return false;
    if ("mineru_image".equals(artifactType)) return true;
    if (!"question_figure".equals(artifactType) || metadata == null || !metadata.isObject())
      return false;
    if (importJobId != null && !importJobId.equals(rowJobId)) return false;
    return metadata.path("source_part_id").isTextual()
        && metadata.path("bundle_hash").isTextual()
        && metadata.path("question_key").isTextual()
        && Set.of("confirmed_part_png", "zjw_content_asset")
            .contains(metadata.path("derived_from").asText(""));
  }
}
