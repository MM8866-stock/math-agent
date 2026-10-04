/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/domain/ContentFingerprint.java）。
 */
package com.mathagent.backend.domain;

import com.fasterxml.jackson.databind.JsonNode;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.text.Normalizer;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 稳定题目内容指纹，逐条对照 Python {@code app/services/questions/fingerprint.py} 与 {@code
 * app/services/questions/normalization.py}。
 *
 * <p>指纹是对外契约的一部分（{@code content_fingerprint} 出现在题目详情里），因此这里不做「等价改写」：正则、字符类、 空白集合与 JSON 编码都必须与
 * Python 产生同一串字节。归一化里的正则已按 Python {@code re} 的语义逐条转写， 包括 {@code str.isspace()} 的空白集合（Java 的 {@code
 * \s} 少了 NBSP、U+2000 段与 U+1C-1F）。
 */
public final class ContentFingerprint {
  private ContentFingerprint() {}

  /**
   * Python {@code str.isspace()} 为真的空白集合；Java 的 {@code \s} 只是其中的 ASCII 子集。
   *
   * <p>Python 的 {@code \s} 与 {@code [^\S\n]} 都基于这个集合，直接换成 Java 的 {@code \s} 会在 NBSP、U+2000～U+200A、
   * U+3000 等处产生不同的归一化结果。
   */
  private static final String PY_WS =
      "[\\t\\n\\u000B\\f\\r\\u001C-\\u001F\\u0085\\u00A0\\u1680\\u2000-\\u200A\\u2028\\u2029"
          + "\\u202F\\u205F\\u3000]";

  /** 同上，去掉换行：对应 Python 的 {@code [^\S\n]}。 */
  private static final String PY_WS_NO_NL =
      "[\\t\\u000B\\f\\r\\u001C-\\u001F\\u0085\\u00A0\\u1680\\u2000-\\u200A\\u2028\\u2029\\u202F"
          + "\\u205F\\u3000]";

  private static final Pattern FORMULA =
      Pattern.compile(
          "\\$\\$(.+?)\\$\\$|\\$(.+?)\\$|\\\\\\[(.+?)\\\\\\]|\\\\\\((.+?)\\\\\\)", Pattern.DOTALL);

  private static final Pattern OPTION_MARKER =
      Pattern.compile("(?<![A-Za-z0-9])([A-HＡ-Ｈ])\\s*[\\.．、:)）]\\s*");

  private static final Pattern QUESTION_NO =
      Pattern.compile("^\\s*(?:(?:第\\s*)?([^\\s.．、)）]+)\\s*[.．、)）]\\s*)");

  private static final String ANSWER_LABEL = "(?:参考答案|答案与解析|答案解析|试题解析|答案|解析|分析|详解|解答)";

  private static final Pattern ANSWER_SECTION =
      Pattern.compile(
          "(?:^"
              + PY_WS_NO_NL
              + "*(?:#{1,6}"
              + PY_WS_NO_NL
              + "*)?|(?<="
              + PY_WS_NO_NL
              + "))(?:\\*\\*|__)?(?:【"
              + ANSWER_LABEL
              + "】(?:\\*\\*|__)?"
              + PY_WS_NO_NL
              + "*[:：]?|"
              + ANSWER_LABEL
              + "(?:\\*\\*|__)?"
              + PY_WS_NO_NL
              + "*[:：](?:\\*\\*|__)?|"
              + ANSWER_LABEL
              + "(?:\\*\\*|__)?"
              + PY_WS_NO_NL
              + "*(?=$))",
          Pattern.MULTILINE | Pattern.CASE_INSENSITIVE | Pattern.UNICODE_CASE);

  private static final Pattern SPACE_RUN = Pattern.compile(PY_WS + "+");

  private static final Pattern TAB_RUN = Pattern.compile("[ \\t]+");

  private static final Pattern OPTION_PREFIX = Pattern.compile("^[A-H]\\s*[\\.、:)）]\\s*");

  /** 规范化后的题目内容，字段与 Python {@code NormalizedQuestion} 一一对应。 */
  public record Normalized(
      String questionType, String stem, List<String> options, List<String> formulas) {}

  /**
   * 计算内容指纹。
   *
   * <p>{@code questionTypeValue} 是数据库里的 PG enum 文本（如 {@code "choice"}）。Python 传入的是 {@code
   * QuestionType} 枚举成员，而 {@code str(QuestionType.choice)} 得到 {@code
   * "QuestionType.choice"}，永远匹配不上别名表， 于是题型一律由题干与选项推断 —— 这是既有行为，必须照搬，不能「修正」成按存储值判定。
   */
  public static String of(
      String questionTypeValue, String stemText, JsonNode optionsJson, JsonNode formulas) {
    Normalized normalized = normalize(questionTypeValue, stemText, optionsJson, formulas);
    Map<String, Object> payload = new TreeMap<>();
    payload.put("formulas", normalized.formulas());
    payload.put("options", normalized.options());
    payload.put("question_type", normalized.questionType());
    payload.put("stem", normalized.stem());
    return sha256(encodePayload(payload));
  }

  /** 按 Python {@code normalize_question} 的顺序归一化：先截答案区，再定公式来源与题型。 */
  public static Normalized normalize(
      String questionTypeValue, String stemText, JsonNode optionsJson, JsonNode formulas) {
    String stem = stemText == null ? "" : stemText;
    String body = questionBody(stem);
    List<String> options = normalizeOptions(optionsJson);
    // 题干被截掉答案区时，公式不再取传入值，改为从题面重新提取。
    JsonNode formulaValue = body.equals(stem) ? formulas : null;
    List<String> normalizedFormulas = normalizeFormulas(formulaValue, body);
    String type = normalizeQuestionType(enumText(questionTypeValue), body, options);
    return new Normalized(type, normalizeStem(body), options, normalizedFormulas);
  }

  /** Python {@code str(QuestionType.x)} 的等价文本；值为 null 时是空串。 */
  private static String enumText(String questionTypeValue) {
    return questionTypeValue == null ? "" : "QuestionType." + questionTypeValue;
  }

  /** 对照 Python {@code question_body}：截取答案区之前的部分。 */
  static String questionBody(String value) {
    Matcher match = ANSWER_SECTION.matcher(value);
    return match.find() ? value.substring(0, match.start()) : value;
  }

  /**
   * 对照 Python {@code normalize_question_type}：先查别名表，再按选项与题干特征推断。
   *
   * <p>别名表的键是 Python 的枚举文本形式（如 {@code "questiontype.choice"}），不是 {@code "choice"}。
   */
  static String normalizeQuestionType(String rawValue, String stem, List<String> options) {
    String stemBody = questionBody(stem);
    String raw =
        (rawValue == null ? "" : rawValue)
            .toLowerCase(Locale.ROOT)
            .replace('-', '_')
            .replace(' ', '_');
    Map<String, String> aliases = new LinkedHashMap<>();
    aliases.put("choice", "choice");
    aliases.put("选择题", "choice");
    aliases.put("单选题", "choice");
    aliases.put("多选题", "choice");
    aliases.put("single_choice", "choice");
    aliases.put("multiple_choice", "choice");
    aliases.put("fill_blank", "fill_blank");
    aliases.put("填空题", "fill_blank");
    aliases.put("subjective", "subjective");
    aliases.put("解答题", "subjective");
    aliases.put("proof", "proof");
    aliases.put("证明题", "proof");
    aliases.put("unknown", "unknown");
    String alias = aliases.get(raw);
    if (alias != null) return alias;
    if (!options.isEmpty()) return "choice";
    if (stemBody.contains("证明")) return "proof";
    if (stemBody.contains("____") || stemBody.contains("填空")) return "fill_blank";
    return "unknown";
  }

  /** 对照 Python {@code normalize_stem}：NFKC、去题号、截选项、压公式与空白。 */
  static String normalizeStem(String value) {
    String text =
        Normalizer.normalize(value, Normalizer.Form.NFKC).replace("\r\n", "\n").replace("\r", "\n");
    text = questionBody(text);
    text = QUESTION_NO.matcher(text).replaceFirst("");
    Matcher markers = OPTION_MARKER.matcher(text);
    if (markers.find()) text = text.substring(0, markers.start());
    text = replaceFormulas(text);
    StringBuilder joined = new StringBuilder();
    for (String line : splitLines(text)) {
      String collapsed = TAB_RUN.matcher(line).replaceAll(" ").strip();
      collapsed = stripPython(collapsed);
      if (collapsed.isEmpty()) continue;
      if (joined.length() > 0) joined.append('\n');
      joined.append(collapsed);
    }
    return stripPython(joined.toString());
  }

  /** 对照 Python {@code _FORMULA_RE.sub(_normalize_formula_match, text)}。 */
  private static String replaceFormulas(String text) {
    Matcher matcher = FORMULA.matcher(text);
    StringBuilder output = new StringBuilder();
    while (matcher.find()) {
      String value = null;
      for (int group = 1; group <= matcher.groupCount(); group++) {
        if (matcher.group(group) != null) {
          value = matcher.group(group);
          break;
        }
      }
      matcher.appendReplacement(
          output, Matcher.quoteReplacement("$" + normalizeFormula(value) + "$"));
    }
    matcher.appendTail(output);
    return output.toString();
  }

  /** 对照 Python {@code normalize_options}：映射按键文本排序，字符串按选项标记切分，其余按序列展开。 */
  static List<String> normalizeOptions(JsonNode value) {
    List<JsonNode> items = new ArrayList<>();
    if (isAbsent(value)) return List.of();
    if (value.isObject()) {
      TreeMap<String, JsonNode> sorted = new TreeMap<>();
      value.fieldNames().forEachRemaining(name -> sorted.put(name, value.get(name)));
      items.addAll(sorted.values());
    } else if (value.isTextual()) {
      // 字符串形态先按选项标记切分，再逐项归一化；没有任何标记时结果为空。
      return splitOptionText(value.asText());
    } else if (value.isArray()) {
      value.forEach(items::add);
    } else {
      items.add(value);
    }
    List<String> normalized = new ArrayList<>();
    for (JsonNode item : items) {
      String option = normalizeOption(pythonText(item));
      if (!option.isEmpty()) normalized.add(option);
    }
    return List.copyOf(normalized);
  }

  /** 对照 Python {@code normalize_options} 的字符串分支：按选项标记切出各段。 */
  private static List<String> splitOptionText(String raw) {
    String text = questionBody(Normalizer.normalize(raw, Normalizer.Form.NFKC));
    List<int[]> spans = new ArrayList<>();
    Matcher markers = OPTION_MARKER.matcher(text);
    while (markers.find()) spans.add(new int[] {markers.start(), markers.end()});
    List<String> normalized = new ArrayList<>();
    for (int index = 0; index < spans.size(); index++) {
      int end = index + 1 < spans.size() ? spans.get(index + 1)[0] : text.length();
      String option = normalizeOption(text.substring(spans.get(index)[1], end));
      if (!option.isEmpty()) normalized.add(option);
    }
    return List.copyOf(normalized);
  }

  /** 对照 Python {@code _normalize_option}：先压空白，再去掉开头的选项标号。 */
  private static String normalizeOption(String value) {
    return OPTION_PREFIX.matcher(collapse(value)).replaceFirst("");
  }

  /** 对照 Python {@code normalize_formulas}：值为空时从题面提取，否则按原值归一化。 */
  static List<String> normalizeFormulas(JsonNode value, String fallbackText) {
    List<String> items = new ArrayList<>();
    if (isAbsent(value)) {
      Matcher matcher = FORMULA.matcher(questionBody(fallbackText == null ? "" : fallbackText));
      while (matcher.find()) {
        for (int group = 1; group <= matcher.groupCount(); group++) {
          if (matcher.group(group) != null) {
            items.add(matcher.group(group));
            break;
          }
        }
      }
    } else if (value.isObject()) {
      TreeMap<String, JsonNode> sorted = new TreeMap<>();
      value.fieldNames().forEachRemaining(name -> sorted.put(name, value.get(name)));
      sorted.values().forEach(node -> items.add(pythonText(node)));
    } else if (value.isArray()) {
      value.forEach(node -> items.add(pythonText(node)));
    } else {
      items.add(pythonText(value));
    }
    List<String> normalized = new ArrayList<>();
    for (String item : items) {
      String formula = normalizeFormula(item);
      if (!formula.isEmpty()) normalized.add(formula);
    }
    return List.copyOf(normalized);
  }

  /** 对照 Python {@code _normalize_formula}：NFKC、去两端空白、删除全部空白。 */
  static String normalizeFormula(String value) {
    return SPACE_RUN
        .matcher(stripPython(Normalizer.normalize(value, Normalizer.Form.NFKC)))
        .replaceAll("");
  }

  /** 对照 Python {@code _collapse}：NFKC、把空白串压成一个空格、去两端空白。 */
  static String collapse(String value) {
    return stripPython(
        SPACE_RUN.matcher(Normalizer.normalize(value, Normalizer.Form.NFKC)).replaceAll(" "));
  }

  /**
   * 对照 Python {@code str.strip()}：按 {@code str.isspace()} 的集合去两端。
   *
   * <p>公开给请求体校验复用：Java 的 {@link String#strip()} 不认 NBSP、U+2007、U+202F 等，直接用它会让 {@code " "}
   * 通过「非空白」校验并写进数据库。
   */
  public static String stripPython(String value) {
    int start = 0;
    int end = value.length();
    while (start < end && isPythonSpace(value.charAt(start))) start++;
    while (end > start && isPythonSpace(value.charAt(end - 1))) end--;
    return value.substring(start, end);
  }

  /** Python {@code str.isspace()} 对单个字符的判定。 */
  private static boolean isPythonSpace(char value) {
    return Character.isWhitespace(value)
        || Character.isSpaceChar(value)
        || value == '\u0085'
        || value == '\u001C'
        || value == '\u001D'
        || value == '\u001E'
        || value == '\u001F';
  }

  /**
   * 对照 Python {@code str.splitlines()} 的换行集合。
   *
   * <p>{@link String#lines()} 只认 {@code \n}、{@code \r}、{@code \r\n}，会漏掉垂直制表、换页与 U+2028/U+2029。
   */
  static List<String> splitLines(String value) {
    List<String> lines = new ArrayList<>();
    int index = 0;
    int start = 0;
    while (index < value.length()) {
      char current = value.charAt(index);
      if (current == '\n'
          || current == '\u000B'
          || current == '\f'
          || current == '\u001C'
          || current == '\u001D'
          || current == '\u001E'
          || current == '\u0085'
          || current == ' '
          || current == ' ') {
        lines.add(value.substring(start, index));
        index++;
        start = index;
      } else if (current == '\r') {
        lines.add(value.substring(start, index));
        index += (index + 1 < value.length() && value.charAt(index + 1) == '\n') ? 2 : 1;
        start = index;
      } else {
        index++;
      }
    }
    if (start < value.length()) lines.add(value.substring(start));
    return lines;
  }

  /**
   * 对照 Python {@code _text(value)}：{@code None} 变空串，其余取 {@code str(value)}。
   *
   * <p>字符串取本身（{@code str("a") == "a"}，不带引号）；容器才走 {@code repr} 风格 —— Python 的 {@code str(list)} 与
   * {@code str(dict)} 就是 {@code repr}。
   */
  static String pythonText(JsonNode value) {
    if (isAbsent(value)) return "";
    if (value.isTextual()) return value.asText();
    return pythonRepr(value);
  }

  private static String pythonRepr(JsonNode value) {
    if (isAbsent(value)) return "None";
    if (value.isBoolean()) return value.asBoolean() ? "True" : "False";
    if (value.isNumber()) return numberText(value);
    if (value.isTextual()) return "'" + pythonStringRepr(value.asText()) + "'";
    if (value.isArray()) {
      List<String> parts = new ArrayList<>();
      value.forEach(item -> parts.add(pythonRepr(item)));
      return "[" + String.join(", ", parts) + "]";
    }
    if (value.isObject()) {
      List<String> parts = new ArrayList<>();
      value
          .fields()
          .forEachRemaining(
              entry ->
                  parts.add(
                      "'"
                          + pythonStringRepr(entry.getKey())
                          + "': "
                          + pythonRepr(entry.getValue())));
      return "{" + String.join(", ", parts) + "}";
    }
    return value.asText();
  }

  /** 整数值按原样输出，小数值保留 Python 的 {@code str(float)} 形态。 */
  private static String numberText(JsonNode value) {
    if (value.isIntegralNumber()) return value.asText();
    BigDecimal decimal = value.decimalValue();
    if (decimal.stripTrailingZeros().scale() <= 0)
      return decimal.stripTrailingZeros().toPlainString() + ".0";
    return Double.toString(value.asDouble());
  }

  /** Python repr 对单引号字符串的转义规则。 */
  private static String pythonStringRepr(String value) {
    StringBuilder output = new StringBuilder();
    for (int index = 0; index < value.length(); index++) {
      char current = value.charAt(index);
      switch (current) {
        case '\\' -> output.append("\\\\");
        case '\'' -> output.append("\\'");
        case '\n' -> output.append("\\n");
        case '\r' -> output.append("\\r");
        case '\t' -> output.append("\\t");
        default -> output.append(current);
      }
    }
    return output.toString();
  }

  /**
   * 对照 Python {@code json.dumps(payload, ensure_ascii=False, separators=(",", ":"),
   * sort_keys=True)}。
   *
   * <p>手写编码而不是走 Jackson：只有这样才能保证分隔符、转义与非 ASCII 直出的行为与 Python 逐字节一致。
   */
  private static String encodePayload(Map<String, Object> payload) {
    StringBuilder output = new StringBuilder("{");
    boolean first = true;
    for (Map.Entry<String, Object> entry : payload.entrySet()) {
      if (!first) output.append(',');
      first = false;
      output.append(encodeString(entry.getKey())).append(':');
      Object value = entry.getValue();
      if (value instanceof List<?> list) {
        output.append('[');
        for (int index = 0; index < list.size(); index++) {
          if (index > 0) output.append(',');
          output.append(encodeString((String) list.get(index)));
        }
        output.append(']');
      } else {
        output.append(encodeString((String) value));
      }
    }
    return output.append('}').toString();
  }

  /** Python {@code json.dumps} 的字符串转义：只转义引号、反斜杠与控制字符，非 ASCII 原样输出。 */
  private static String encodeString(String value) {
    StringBuilder output = new StringBuilder("\"");
    for (int index = 0; index < value.length(); index++) {
      char current = value.charAt(index);
      switch (current) {
        case '"' -> output.append("\\\"");
        case '\\' -> output.append("\\\\");
        case '\b' -> output.append("\\b");
        case '\t' -> output.append("\\t");
        case '\n' -> output.append("\\n");
        case '\f' -> output.append("\\f");
        case '\r' -> output.append("\\r");
        default -> {
          if (current < 0x20) output.append(String.format("\\u%04x", (int) current));
          else output.append(current);
        }
      }
    }
    return output.append('"').toString();
  }

  private static boolean isAbsent(JsonNode value) {
    return value == null || value.isNull() || value.isMissingNode();
  }

  private static String sha256(String value) {
    try {
      MessageDigest digest = MessageDigest.getInstance("SHA-256");
      byte[] hashed = digest.digest(value.getBytes(StandardCharsets.UTF_8));
      StringBuilder output = new StringBuilder();
      for (byte item : hashed) output.append(String.format("%02x", item));
      return output.toString();
    } catch (NoSuchAlgorithmException error) {
      throw new IllegalStateException("SHA_256_UNAVAILABLE");
    }
  }
}
