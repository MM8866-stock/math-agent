/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/domain/ProviderCreateInput.java）。
 */
package com.mathagent.backend.domain;

import com.fasterxml.jackson.databind.JsonNode;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * 新建模型提供方的请求校验，对照 Python {@code ModelProviderCreate}。
 *
 * <p>校验失败按 FastAPI 的 **422** 字段级形状返回（{@code detail} 数组），不是 400 —— 与出站地址被 SSRF 守卫拒绝时的 400 是两条不同的路径。
 */
public final class ProviderCreateInput {
  /** 允许的 API 风格。 */
  public static final Set<String> API_STYLES =
      Set.of("chat_completions", "responses", "anthropic_messages", "google_generative_ai");

  /** 不允许管理员自定义的请求头；密钥与传输头必须由适配器掌握。 */
  private static final Set<String> RESERVED_HEADERS =
      Set.of(
          "authorization",
          "proxy-authorization",
          "cookie",
          "set-cookie",
          "host",
          "content-length",
          "transfer-encoding",
          "connection");

  private static final int MAX_HEADERS = 64;
  private static final int MAX_HEADER_VALUE = 4096;
  private static final int MAX_MODELS = 500;
  private static final int MIN_API_KEY = 8;
  private static final int MAX_API_KEY = 4096;

  private static final com.fasterxml.jackson.databind.ObjectMapper JSON =
      new com.fasterxml.jackson.databind.ObjectMapper();

  private ProviderCreateInput() {}

  /** 字段级校验失败：与 Python 的 422 detail 同形。 */
  public static final class Invalid extends RuntimeException {
    private final List<Map<String, Object>> detail;

    /** 记录全部字段错误；Python 会一次报出所有不合法字段。 */
    public Invalid(List<Map<String, Object>> detail) {
      this.detail = detail;
    }

    /** 422 响应体的 {@code detail} 数组。 */
    public List<Map<String, Object>> detail() {
      return detail;
    }
  }

  /** 校验后的请求。 */
  public record Valid(
      String name,
      String providerType,
      String apiUrl,
      String apiKey,
      String modelName,
      boolean enabled,
      String apiStyle,
      Map<String, String> headers,
      List<Model> models) {}

  /** 单个模型配置，字段与 Python {@code ModelProviderModelInput} 对齐。 */
  public record Model(
      String id,
      String displayName,
      String alias,
      int contextWindow,
      int maxOutputTokens,
      List<String> thinkingLevels,
      String defaultThinkingLevel,
      boolean supportsReasoning,
      boolean supportsChat,
      boolean supportsEmbeddings,
      Boolean supportsImages,
      Boolean supportsDocuments,
      boolean supportsTools,
      boolean supportsStructuredOutput,
      boolean supportsTemperature,
      boolean availableForSubagents,
      JsonNode capabilities,
      String source) {}

  /** 从已解析的 JSON 数组校验模型列表；供更新路径复用同一套字段规则。 */
  public static List<Model> parseModels(JsonNode raw) {
    List<Map<String, Object>> errors = new ArrayList<>();
    List<Model> models = models(JSON.convertValue(raw, Object.class), errors);
    if (!errors.isEmpty()) throw new Invalid(errors);
    return models;
  }

  /** 校验并规范化请求体；不合法时抛 {@link Invalid}。 */
  public static Valid parse(Map<String, Object> body) {
    List<Map<String, Object>> errors = new ArrayList<>();
    String name = text(body, "name", true, 128, errors);
    String providerType = optionalText(body, "provider_type", "custom", 64, errors);
    String apiUrl = normalizeApiUrl(text(body, "api_url", true, 2048, errors), errors);
    String apiKey = normalizeApiKey(text(body, "api_key", true, MAX_API_KEY, errors), errors);
    String modelName = optionalText(body, "model_name", null, 256, errors);
    boolean enabled = !body.containsKey("enabled") || truthy(body.get("enabled"));
    String apiStyle = optionalText(body, "api_style", "chat_completions", 64, errors);
    if (apiStyle != null && !API_STYLES.contains(apiStyle)) {
      error(
          errors,
          "literal_error",
          "api_style",
          "Input should be a valid literal",
          body.get("api_style"));
    }
    Map<String, String> headers = headers(body.get("headers"), errors);
    List<Model> models = models(body.get("models"), errors);
    if (models.isEmpty() && modelName == null) {
      error(errors, "value_error", "models", "at least one configured model is required", null);
    }
    Set<String> ids = new LinkedHashSet<>();
    for (Model model : models) {
      if (!ids.add(model.id().toLowerCase(Locale.ROOT))) {
        error(errors, "value_error", "models", "configured model ids must be unique", null);
      }
    }
    if (("responses".equals(apiStyle) || "anthropic_messages".equals(apiStyle))
        && models.stream().anyMatch(Model::supportsEmbeddings)) {
      error(errors, "value_error", "models", apiStyle + " does not support embeddings", null);
    }
    if (!errors.isEmpty()) throw new Invalid(errors);
    return new Valid(
        name, providerType, apiUrl, apiKey, modelName, enabled, apiStyle, headers, models);
  }

  /** api_url：去尾斜杠的绝对 HTTP(S) 地址，不带凭据、查询串或锚点。 */
  private static String normalizeApiUrl(String value, List<Map<String, Object>> errors) {
    if (value == null) return null;
    String normalized = stripTrailingSlashes(value);
    String scheme =
        normalized.contains("://")
            ? normalized.substring(0, normalized.indexOf("://")).toLowerCase(Locale.ROOT)
            : "";
    if (!scheme.equals("http") && !scheme.equals("https")) {
      error(
          errors, "value_error", "api_url", "api_url must be an absolute HTTP or HTTPS URL", value);
      return normalized;
    }
    int start = normalized.indexOf("://") + 3;
    int end = normalized.length();
    for (int index = start; index < normalized.length(); index++) {
      char c = normalized.charAt(index);
      if (c == '/' || c == '?' || c == '#') {
        end = index;
        break;
      }
    }
    String authority = normalized.substring(start, end);
    String rest = normalized.substring(end);
    if (authority.contains("@")) {
      error(errors, "value_error", "api_url", "api_url must not contain credentials", value);
    }
    if (rest.contains("?") || rest.contains("#")) {
      error(
          errors,
          "value_error",
          "api_url",
          "api_url must not contain a query string or fragment",
          value);
    }
    return normalized;
  }

  /** api_key：去空白且至少 8 个字符。 */
  private static String normalizeApiKey(String value, List<Map<String, Object>> errors) {
    if (value == null) return null;
    String normalized = value.strip();
    if (normalized.length() < MIN_API_KEY) {
      error(
          errors,
          "string_too_short",
          "api_key",
          "api_key must contain at least 8 characters",
          value);
    }
    return normalized;
  }

  /** 自定义请求头：名称合法、不占用保留头、值不含换行且长度受限。 */
  private static Map<String, String> headers(Object raw, List<Map<String, Object>> errors) {
    if (raw == null || !(raw instanceof Map<?, ?> map)) return Map.of();
    if (map.size() > MAX_HEADERS) {
      error(errors, "value_error", "headers", "headers must contain at most 64 entries", null);
      return Map.of();
    }
    Map<String, String> normalized = new LinkedHashMap<>();
    for (Map.Entry<?, ?> entry : map.entrySet()) {
      String key = String.valueOf(entry.getKey()).strip();
      String value = entry.getValue() == null ? "" : String.valueOf(entry.getValue());
      if (!isFieldName(key)) {
        error(errors, "value_error", "headers", "header names must be valid HTTP field names", key);
        continue;
      }
      if (RESERVED_HEADERS.contains(key.toLowerCase(Locale.ROOT))) {
        error(errors, "value_error", "headers", "header is reserved: " + key, key);
        continue;
      }
      if (value.contains("\r") || value.contains("\n") || value.length() > MAX_HEADER_VALUE) {
        error(
            errors,
            "value_error",
            "headers",
            "header values must not contain newlines and may be at most 4096 characters",
            value);
        continue;
      }
      normalized.put(key, value);
    }
    return normalized;
  }

  /** 模型列表：逐项按 Python 的字段约束校验，缺省补默认值。 */
  private static List<Model> models(Object raw, List<Map<String, Object>> errors) {
    List<Model> out = new ArrayList<>();
    if (raw == null) return out;
    if (!(raw instanceof List<?> list)) {
      error(errors, "list_type", "models", "Input should be a valid list", raw);
      return out;
    }
    if (list.size() > MAX_MODELS) {
      error(errors, "too_long", "models", "List should have at most 500 items", null);
      return out;
    }
    for (Object item : list) {
      if (!(item instanceof Map<?, ?> map)) {
        error(
            errors, "model_attributes_type", "models", "Input should be a valid dictionary", item);
        continue;
      }
      Map<String, Object> model = new LinkedHashMap<>();
      for (Map.Entry<?, ?> entry : map.entrySet()) {
        model.put(String.valueOf(entry.getKey()), entry.getValue());
      }
      String id = text(model, "id", true, 256, errors);
      String displayName = optionalText(model, "display_name", null, 256, errors);
      String alias = optionalText(model, "alias", null, 128, errors);
      int contextWindow = boundedInt(model, "context_window", 8192, 1, 1_000_000, errors);
      int maxOutputTokens = boundedInt(model, "max_output_tokens", 4096, 1, 1_000_000, errors);
      List<String> levels = levels(model.get("thinking_levels"), errors);
      String defaultLevel = optionalText(model, "default_thinking_level", null, 32, errors);
      boolean reasoning = flag(model, "supports_reasoning", false);
      boolean chat = flag(model, "supports_chat", true);
      boolean embeddings = flag(model, "supports_embeddings", false);
      boolean tools = flag(model, "supports_tools", false);
      boolean structured = flag(model, "supports_structured_output", false);
      boolean temperature = flag(model, "supports_temperature", true);
      boolean subagents = flag(model, "available_for_subagents", false);
      Boolean images = nullableFlag(model.get("supports_images"));
      Boolean documents = nullableFlag(model.get("supports_documents"));
      String source = optionalText(model, "source", "custom", 32, errors);
      if (!chat && !embeddings) {
        error(errors, "value_error", "models", "a model must support chat or embeddings", id);
      }
      // Python 的模型级校验：不支持推理时把级别与默认级别一起压成 off。
      if (!reasoning) {
        levels = List.of("off");
        defaultLevel = "off";
      } else if (defaultLevel != null && !levels.contains(defaultLevel)) {
        error(
            errors,
            "value_error",
            "models",
            "default_thinking_level must be included in thinking_levels",
            defaultLevel);
      }
      out.add(
          new Model(
              id,
              displayName == null ? id : displayName,
              alias,
              contextWindow,
              maxOutputTokens,
              levels,
              defaultLevel,
              reasoning,
              chat,
              embeddings,
              images,
              documents,
              tools,
              structured,
              temperature,
              subagents,
              model.get("capabilities") instanceof Map<?, ?> caps
                  ? JSON.valueToTree(caps)
                  : JSON.createObjectNode(),
              source == null ? "custom" : source));
    }
    return out;
  }

  /** 思考级别：去重保序，取值限定在枚举内。 */
  private static List<String> levels(Object raw, List<Map<String, Object>> errors) {
    List<String> out = new ArrayList<>();
    if (raw == null) return List.of("off");
    if (!(raw instanceof List<?> list)) {
      error(errors, "list_type", "thinking_levels", "Input should be a valid list", raw);
      return List.of("off");
    }
    for (Object item : list) {
      String value = String.valueOf(item);
      if (!ModelProviderWriteSupport.THINKING_LEVELS.contains(value)) {
        error(errors, "literal_error", "thinking_levels", "Input should be a valid literal", value);
        continue;
      }
      if (!out.contains(value)) out.add(value);
    }
    return out.isEmpty() ? List.of("off") : out;
  }

  /** 必填字符串：去空白且不得为空。 */
  private static String text(
      Map<String, Object> body,
      String field,
      boolean required,
      int max,
      List<Map<String, Object>> errors) {
    Object raw = body.get(field);
    if (raw == null) {
      if (required) error(errors, "missing", field, "Field required", null);
      return null;
    }
    if (!(raw instanceof String value)) {
      error(errors, "string_type", field, "Input should be a valid string", raw);
      return null;
    }
    String normalized = value.strip();
    if (normalized.isEmpty()) {
      error(errors, "value_error", field, field + " must not be empty", value);
      return null;
    }
    if (normalized.length() > max) {
      error(
          errors,
          "string_too_long",
          field,
          "String should have at most " + max + " characters",
          value);
      return null;
    }
    return normalized;
  }

  /** 可选字符串：缺失或为 null 返回 fallback。 */
  private static String optionalText(
      Map<String, Object> body,
      String field,
      String fallback,
      int max,
      List<Map<String, Object>> errors) {
    Object raw = body.get(field);
    if (raw == null) return fallback;
    if (!(raw instanceof String value)) {
      error(errors, "string_type", field, "Input should be a valid string", raw);
      return fallback;
    }
    String normalized = value.strip();
    if (normalized.isEmpty()) {
      error(errors, "value_error", field, field + " must not be empty", value);
      return fallback;
    }
    if (normalized.length() > max) {
      error(
          errors,
          "string_too_long",
          field,
          "String should have at most " + max + " characters",
          value);
      return fallback;
    }
    return normalized;
  }

  /** 整数区间校验；缺失或非法都回默认值并记错。 */
  private static int boundedInt(
      Map<String, Object> body,
      String field,
      int fallback,
      int min,
      int max,
      List<Map<String, Object>> errors) {
    Object raw = body.get(field);
    if (raw == null) return fallback;
    if (!(raw instanceof Integer) && !(raw instanceof Long)) {
      error(errors, "int_type", field, "Input should be a valid integer", raw);
      return fallback;
    }
    int value = ((Number) raw).intValue();
    if (value < min || value > max) {
      error(
          errors, "less_than_equal", field, "Input should be between " + min + " and " + max, raw);
      return fallback;
    }
    return value;
  }

  /** 布尔字段：缺失取默认，显式 null 取默认，非布尔记错。 */
  private static boolean flag(Map<String, Object> body, String field, boolean fallback) {
    Object raw = body.get(field);
    return raw instanceof Boolean value ? value : fallback;
  }

  /** 三态布尔：null 保持 null，用于服务商未声明的能力位。 */
  private static Boolean nullableFlag(Object raw) {
    return raw instanceof Boolean value ? value : null;
  }

  /** Python 的真值判定：只有显式 false 与 0 之类算假，这里只处理布尔与数字。 */
  private static boolean truthy(Object raw) {
    if (raw instanceof Boolean value) return value;
    if (raw instanceof Number number) return number.doubleValue() != 0.0;
    return true;
  }

  /** HTTP 字段名：字母数字加受限符号集。 */
  private static boolean isFieldName(String value) {
    if (value.isEmpty()) return false;
    for (char c : value.toCharArray()) {
      boolean allowed =
          (c >= 'a' && c <= 'z')
              || (c >= 'A' && c <= 'Z')
              || (c >= '0' && c <= '9')
              || "!#$%&'*+-.^_`|~".indexOf(c) >= 0;
      if (!allowed) return false;
    }
    return true;
  }

  private static String stripTrailingSlashes(String value) {
    int end = value.length();
    while (end > 0 && value.charAt(end - 1) == '/') end--;
    return value.substring(0, end);
  }

  private static void error(
      List<Map<String, Object>> errors, String type, String field, String message, Object input) {
    Map<String, Object> item = new LinkedHashMap<>();
    item.put("type", type);
    item.put("loc", List.of("body", field));
    item.put("msg", message);
    item.put("input", input);
    errors.add(item);
  }
}
