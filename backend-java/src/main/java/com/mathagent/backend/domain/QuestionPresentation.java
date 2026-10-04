/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/domain/QuestionPresentation.java）。
 */
package com.mathagent.backend.domain;

import com.fasterxml.jackson.databind.JsonNode;
import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 候选/题目展示投影，对照 Python {@code app/services/questions/review_text.py} 的 {@code
 * present_review_content} 与 {@code app/services/questions/normalization.py} 的 {@code
 * strip_original_question_no}。
 *
 * <p>本切片只覆盖审核读取用到的输入（无 markdown 原文、简单题号前缀），markdown 标记行与公式/选项拆分留到需要它们的切片。
 */
public final class QuestionPresentation {
  private static final Pattern ORIGINAL_NUMBER =
      Pattern.compile(
          "^(?<prefix>[ \\t]*)(?<number>[0-9]{1,3})[ \\t]*[.．、)）](?![ \\t]*[0-9])[ \\t]*");

  private QuestionPresentation() {}

  /** 展示结果：markdown 原文、展示题干、选项与解析出的题型。 */
  public record Result(
      String markdown, String stemText, List<String> options, String questionType) {}

  /** 由切题证据与已存字段恢复展示内容。 */
  public static Result present(
      JsonNode splitEvidence,
      String stemText,
      JsonNode optionsJson,
      String questionType,
      String questionNo) {
    String markdown = clean(text(splitEvidence, "content_markdown"));
    String storedStem = clean(stemText);
    List<String> storedOptions = optionList(optionsJson);
    // 没有原文时不会做选项拆分，因此展示题干直接取已存字段。
    List<String> options = usable(storedOptions) ? storedOptions : List.of();
    String stem = stripOriginalQuestionNo(storedStem, questionNo);
    String resolved = questionType == null ? "unknown" : questionType;
    if (options.size() >= 2 && ("unknown".equals(resolved) || "choice".equals(resolved))) {
      resolved = "choice";
    } else if ("choice".equals(resolved) && options.isEmpty()) {
      resolved = "unknown";
    }
    return new Result(markdown, stem, options, resolved);
  }

  /** 仅在题干开头题号与独立原卷题号一致且后面仍有内容时移除。 */
  public static String stripOriginalQuestionNo(String value, String questionNo) {
    if (value == null) return null;
    if (questionNo == null || !questionNo.matches("[0-9]{1,3}")) return value;
    Matcher match = ORIGINAL_NUMBER.matcher(value);
    if (!match.find() || !questionNo.equals(match.group("number"))) return value;
    if (value.substring(match.end()).isBlank()) return value;
    return match.group("prefix") + value.substring(match.end());
  }

  /** 清洗选项列表：任一项非法则整体作废，与 Python {@code clean_option_list} 一致。 */
  public static List<String> optionList(JsonNode value) {
    if (value == null || value.isNull()) return List.of();
    JsonNode items = value;
    if (value.isObject() && value.has("options")) items = value.get("options");
    if (items == null || !items.isArray()) return List.of();
    List<String> cleaned = new ArrayList<>();
    for (JsonNode item : items) {
      String text = item.isTextual() ? item.asText() : text(item, "text");
      if (text == null) return List.of();
      String value2 = clean(text);
      if (value2.isEmpty()) return List.of();
      cleaned.add(value2);
    }
    return cleaned;
  }

  /** 对照 Python {@code _options_usable}：至少两项、无超长项与未闭合公式。 */
  public static boolean usable(List<String> options) {
    if (options == null || options.size() < 2) return false;
    for (String option : options) {
      if (option.length() > 280 || option.contains("```") || option.contains("mineru-algorithm"))
        return false;
      long dollars = option.chars().filter(ch -> ch == '$').count();
      if (dollars % 2 == 1) return false;
    }
    return true;
  }

  /** 基础清洗：统一换行并去掉首尾空白；空值按空串处理。 */
  private static String clean(String value) {
    if (value == null) return "";
    return value.replace("\r\n", "\n").replace('\r', '\n').trim();
  }

  private static String text(JsonNode node, String field) {
    if (node == null || !node.isObject()) return null;
    JsonNode value = node.get(field);
    return value != null && value.isTextual() ? value.asText() : null;
  }
}
