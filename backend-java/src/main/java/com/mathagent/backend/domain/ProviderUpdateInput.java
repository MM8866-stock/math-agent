/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/domain/ProviderUpdateInput.java）。
 */
package com.mathagent.backend.domain;

import com.fasterxml.jackson.databind.JsonNode;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 更新模型提供方的请求校验，对照 Python {@code ModelProviderUpdate}。
 *
 * <p>字段全部可选，用 {@code version} 做乐观锁。{@code replace_api_key} 与 {@code clear_headers}
 * 是**动作开关**而不是字段值：前者要求同时给出新密钥，后者优先于 {@code headers}。
 */
public final class ProviderUpdateInput {
  /** 校验后的请求。 */
  public record Valid(
      int version,
      String name,
      String apiUrl,
      String apiKey,
      boolean replaceApiKey,
      boolean confirmReplaceApiKey,
      String apiStyle,
      Map<String, String> headers,
      JsonNode models,
      boolean clearHeaders) {}

  private ProviderUpdateInput() {}

  /** 校验并规范化请求体；不合法时抛 {@link ProviderCreateInput.Invalid}。 */
  public static Valid parse(Map<String, Object> body) {
    List<Map<String, Object>> errors = new java.util.ArrayList<>();
    Object rawVersion = body.get("version");
    if (rawVersion == null) {
      errors.add(detail("missing", "version", "Field required"));
    } else if (!(rawVersion instanceof Integer) && !(rawVersion instanceof Long)) {
      errors.add(detail("int_type", "version", "Input should be a valid integer"));
    }
    int version = rawVersion instanceof Number number ? number.intValue() : 0;
    if (rawVersion != null && version < 1) {
      errors.add(
          detail("greater_than_equal", "version", "Input should be greater than or equal to 1"));
    }
    String name = optionalText(body, "name", 128, errors);
    String apiUrl = optionalText(body, "api_url", 2048, errors);
    String apiKey = optionalText(body, "api_key", 4096, errors);
    String apiStyle = optionalText(body, "api_style", 64, errors);
    if (apiStyle != null && !ProviderCreateInput.API_STYLES.contains(apiStyle)) {
      errors.add(detail("literal_error", "api_style", "Input should be a valid literal"));
    }
    boolean replaceApiKey = truthy(body.get("replace_api_key"));
    boolean confirmReplaceApiKey = truthy(body.get("confirm_replace_api_key"));
    boolean clearHeaders = truthy(body.get("clear_headers"));
    // 换钥必须同时给出新密钥，否则会写进一个「已替换但没有新值」的矛盾状态。
    if (replaceApiKey && (apiKey == null || apiKey.strip().length() < 8)) {
      errors.add(
          detail("string_too_short", "api_key", "api_key must contain at least 8 characters"));
    }
    Map<String, String> headers = headers(body.get("headers"), errors);
    JsonNode models =
        body.get("models") == null
            ? null
            : new com.fasterxml.jackson.databind.ObjectMapper().valueToTree(body.get("models"));
    if (!errors.isEmpty()) throw new ProviderCreateInput.Invalid(errors);
    return new Valid(
        version,
        name,
        apiUrl,
        apiKey == null ? null : apiKey.strip(),
        replaceApiKey,
        confirmReplaceApiKey,
        apiStyle,
        headers,
        models,
        clearHeaders);
  }

  /** 自定义请求头：只做名称与值的形状校验，`****` 的合并留给服务层。 */
  private static Map<String, String> headers(Object raw, List<Map<String, Object>> errors) {
    if (raw == null) return null;
    if (!(raw instanceof Map<?, ?> map)) {
      errors.add(detail("model_attributes_type", "headers", "Input should be a valid dictionary"));
      return null;
    }
    Map<String, String> out = new LinkedHashMap<>();
    for (Map.Entry<?, ?> entry : map.entrySet()) {
      String key = String.valueOf(entry.getKey()).strip();
      String value = entry.getValue() == null ? "" : String.valueOf(entry.getValue());
      if (key.isEmpty()) {
        errors.add(detail("value_error", "headers", "header names must be valid HTTP field names"));
        continue;
      }
      if (value.contains("\r") || value.contains("\n") || value.length() > 4096) {
        errors.add(
            detail(
                "value_error",
                "headers",
                "header values must not contain newlines and may be at most 4096 characters"));
        continue;
      }
      out.put(key, value);
    }
    return out;
  }

  /** 可选字符串：缺失或 null 返回 null，空串按错误拒绝。 */
  private static String optionalText(
      Map<String, Object> body, String field, int max, List<Map<String, Object>> errors) {
    Object raw = body.get(field);
    if (raw == null) return null;
    if (!(raw instanceof String value)) {
      errors.add(detail("string_type", field, "Input should be a valid string"));
      return null;
    }
    if (value.strip().isEmpty()) {
      errors.add(detail("value_error", field, field + " must not be empty"));
      return null;
    }
    if (value.length() > max) {
      errors.add(
          detail("string_too_long", field, "String should have at most " + max + " characters"));
      return null;
    }
    return value.strip();
  }

  /** Python 的真值判定：只有显式 false 与数值 0 算假。 */
  private static boolean truthy(Object raw) {
    if (raw instanceof Boolean value) return value;
    if (raw instanceof Number number) return number.doubleValue() != 0.0;
    return false;
  }

  /** 单条 422 detail 项。 */
  private static Map<String, Object> detail(String type, String field, String message) {
    Map<String, Object> item = new LinkedHashMap<>();
    item.put("type", type);
    item.put("loc", List.of("body", field));
    item.put("msg", message);
    item.put("input", null);
    return item;
  }
}
