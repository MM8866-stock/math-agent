/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ImportZjwBatchRequest.java）。
 */
package com.mathagent.backend.api;

import com.mathagent.contracts.pythoncapabilities.v1.SubmitZjwBatchRequest;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * 组卷网批次提交请求的解析与校验，对照 Python 的 {@code ZjwBatchRequest}。
 *
 * <p>校验在 Java 入口完成，按 FastAPI/Pydantic 的 422 字段级形状返回；RPC 侧只做同一组约束的 兜底（防止非 Java 调用方绕过），不伪造原生错误体 —— 与
 * `list_parameters` 同口径。
 *
 * <p>默认值必须与 Python 一致：`subject=math`、`auto_paginate=true`、 访问间隔 `10..20`
 * 秒、`review_mode=manual`。proto 侧这些字段声明为 `optional`， 因此「未设置」与「显式设为默认值」不会混淆。
 */
final class ImportZjwBatchRequest {
  static final String SUBJECT_DEFAULT = "math";
  static final String REVIEW_MODE_DEFAULT = "manual";
  private static final List<String> REVIEW_MODES = List.of("manual", "automatic");
  private static final List<String> SOURCE_EDITIONS = List.of("student", "annotated");
  private static final int MAX_SUBJECT_CHARS = 64;
  private static final int MAX_PIPELINE_VERSION_CHARS = 64;
  private static final int INTERVAL_MIN = 10;
  private static final int INTERVAL_MAX = 20;
  private static final List<String> ALLOWED =
      List.of(
          "urls",
          "subject",
          "auto_paginate",
          "max_pages",
          "max_new_papers",
          "request_interval_min_seconds",
          "request_interval_max_seconds",
          "recognition_mode",
          "pipeline_version",
          "review_mode",
          "source_edition");

  private ImportZjwBatchRequest() {}

  /** 解析请求体；任何不合法都抛 {@link RequestValidation}（422），不静默补默认值。 */
  static SubmitZjwBatchRequest parse(Map<String, Object> body) {
    for (String name : body.keySet()) {
      if (!ALLOWED.contains(name)) {
        throw new RequestValidation(
            "extra_forbidden",
            "body",
            name,
            "Extra inputs are not permitted",
            body.get(name),
            null);
      }
    }
    if (!body.containsKey("urls")) {
      throw new RequestValidation("missing", "body", "urls", "Field required", null, null);
    }
    SubmitZjwBatchRequest.Builder builder = SubmitZjwBatchRequest.newBuilder();
    for (String line : urls(body.get("urls"))) builder.addUrls(line);
    builder.setSubject(subject(body.get("subject")));
    builder.setAutoPaginate(bool(body.get("auto_paginate"), "auto_paginate", true));
    setPositive(builder, body, "max_pages", "setMaxPages");
    setPositive(builder, body, "max_new_papers", "setMaxNewPapers");
    int minimum =
        integer(
            body.get("request_interval_min_seconds"), "request_interval_min_seconds", INTERVAL_MIN);
    int maximum =
        integer(
            body.get("request_interval_max_seconds"), "request_interval_max_seconds", INTERVAL_MAX);
    requireRange(minimum, "request_interval_min_seconds");
    requireRange(maximum, "request_interval_max_seconds");
    if (minimum > maximum) {
      throw new RequestValidation(
          "value_error",
          "body",
          "request_interval_min_seconds",
          "Value error, request_interval_min_seconds must not exceed request_interval_max_seconds",
          minimum,
          null);
    }
    builder.setRequestIntervalMinSeconds(minimum).setRequestIntervalMaxSeconds(maximum);
    literal(builder, body, "recognition_mode", "setRecognitionMode", null);
    literal(builder, body, "pipeline_version", "setPipelineVersion", MAX_PIPELINE_VERSION_CHARS);
    builder.setReviewMode(
        literal(body.get("review_mode"), "review_mode", REVIEW_MODES, REVIEW_MODE_DEFAULT));
    literal(builder, body, "source_edition", "setSourceEdition", SOURCE_EDITIONS);
    return builder.build();
  }

  /**
   * urls 允许字符串（按行切分）或字符串数组；两种形式都至少要有一项。
   *
   * <p>与 Python 的 `splitlines()` 同口径：**不做 strip、不丢空行** —— 只有完全空的字符串 才算没有行。Java 更严会让 Python
   * 原本接受的请求变成 422，属于契约变化。
   */
  private static List<String> urls(Object raw) {
    if (raw instanceof String text) {
      List<String> lines = new ArrayList<>();
      if (!text.isEmpty()) {
        for (String line : text.split("\r\n|\r|\n", -1)) lines.add(line);
      }
      if (lines.isEmpty()) {
        throw new RequestValidation(
            "value_error",
            "body",
            "urls",
            "Value error, urls must contain at least one line",
            raw,
            null);
      }
      return lines;
    }
    if (raw instanceof List<?> items) {
      List<String> lines = new ArrayList<>();
      for (Object item : items) {
        if (!(item instanceof String text)) {
          throw new RequestValidation(
              "string_type", "body", "urls", "Input should be a valid string", item, null);
        }
        lines.add(text);
      }
      if (lines.isEmpty()) {
        throw new RequestValidation(
            "value_error",
            "body",
            "urls",
            "Value error, urls must contain at least one item",
            raw,
            null);
      }
      return lines;
    }
    throw new RequestValidation(
        "string_type", "body", "urls", "Input should be a valid string or list", raw, null);
  }

  /** 学科：必须是字符串、非空白且不超过 64 字符。 */
  private static String subject(Object raw) {
    if (raw == null) return SUBJECT_DEFAULT;
    if (!(raw instanceof String text)) {
      throw new RequestValidation(
          "string_type", "body", "subject", "Input should be a valid string", raw, null);
    }
    if (text.isBlank()) {
      throw new RequestValidation(
          "value_error", "body", "subject", "Value error, subject must not be empty", raw, null);
    }
    if (text.length() > MAX_SUBJECT_CHARS) {
      throw new RequestValidation(
          "string_too_long",
          "body",
          "subject",
          "String should have at most " + MAX_SUBJECT_CHARS + " characters",
          raw,
          Map.of("max_length", MAX_SUBJECT_CHARS));
    }
    return text;
  }

  /** 可选布尔：未给默认值；给了但不是布尔即 422。 */
  private static boolean bool(Object raw, String field, boolean fallback) {
    if (raw == null) return fallback;
    if (raw instanceof Boolean value) return value;
    throw new RequestValidation(
        "bool_parsing", "body", field, "Input should be a valid boolean", raw, null);
  }

  /** 可选正整数：未给不设；给了就必须是 >=1 的整数。 */
  private static void setPositive(
      SubmitZjwBatchRequest.Builder builder,
      Map<String, Object> body,
      String field,
      String setter) {
    Object raw = body.get(field);
    if (raw == null) return;
    int value = integer(raw, field, 0);
    if (value < 1) {
      throw new RequestValidation(
          "greater_than_equal",
          "body",
          field,
          "Input should be greater than or equal to 1",
          raw,
          Map.of("ge", 1));
    }
    switch (setter) {
      case "setMaxPages" -> builder.setMaxPages(value);
      case "setMaxNewPapers" -> builder.setMaxNewPapers(value);
      default -> throw new IllegalStateException(setter);
    }
  }

  /** 访问间隔必须落在 10..20 秒。 */
  private static void requireRange(int value, String field) {
    if (value < INTERVAL_MIN || value > INTERVAL_MAX) {
      throw new RequestValidation(
          "less_than_equal",
          "body",
          field,
          "Input should be less than or equal to " + INTERVAL_MAX,
          value,
          Map.of("le", INTERVAL_MAX));
    }
  }

  private static int integer(Object raw, String field, int fallback) {
    if (raw == null) return fallback;
    if (raw instanceof Integer value) return value;
    if (raw instanceof Long value && value == value.intValue()) return value.intValue();
    throw new RequestValidation(
        "int_parsing", "body", field, "Input should be a valid integer", raw, null);
  }

  /** 枚举取值：未给不设（或套默认），给了就必须在集合内。 */
  private static void literal(
      SubmitZjwBatchRequest.Builder builder,
      Map<String, Object> body,
      String field,
      String setter,
      Object allowed) {
    Object raw = body.get(field);
    if (raw == null) return;
    List<String> values = allowed instanceof List<?> list ? castStrings(list) : null;
    String value = literal(raw, field, values, null);
    if (value == null) return;
    switch (setter) {
      case "setRecognitionMode" -> builder.setRecognitionMode(value);
      case "setPipelineVersion" -> builder.setPipelineVersion(value);
      case "setSourceEdition" -> builder.setSourceEdition(value);
      default -> throw new IllegalStateException(setter);
    }
  }

  /** 单值枚举校验；`fallback` 只在未给时使用。 */
  private static String literal(Object raw, String field, List<String> allowed, String fallback) {
    if (raw == null) return fallback;
    if (!(raw instanceof String text) || (allowed != null && !allowed.contains(text))) {
      throw new RequestValidation(
          "literal_error",
          "body",
          field,
          "Input should be " + (allowed == null ? "a string" : String.join(" or ", allowed)),
          raw,
          null);
    }
    return text;
  }

  private static List<String> castStrings(List<?> items) {
    List<String> values = new ArrayList<>();
    for (Object item : items) values.add(String.valueOf(item));
    return values;
  }
}
