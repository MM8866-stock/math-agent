/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/domain/BindingParameters.java）。
 */
package com.mathagent.backend.domain;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/**
 * 绑定参数的响应投影，对照 Python {@code _response_parameters} 与 {@code ModelBindingResponse.parameters} 的联合类型。
 *
 * <p>两步顺序不能换：
 *
 * <ol>
 *   <li>对话补全用途（切题与三个裁剪用途）**只保留 {@code QuestionSplitParameters} 的字段**，其余用途原样透传。
 *   <li>把结果交给 {@code QuestionEmbeddingParameters | QuestionSplitParameters} 的智能并集：**取第一个
 *       能通过校验的成员**。两个模型都是 {@code extra="forbid"}，所以「键全在 embedding 字段集里且取值 合法」就选 embedding，否则退到
 *       split；两个都不过就是校验错（Python 侧 500）。
 * </ol>
 *
 * <p>因此这**不是**「按用途选模型」：同一个 purpose 下 {@code timeout_seconds=300} 走 embedding、 {@code 301} 走
 * split，因为 301 超出了 embedding 的上限。选择结果还会把缺失字段补成默认值， 所以响应里的 parameters 是「校验后的完整模型」，不是库里的原始字典。
 */
public final class BindingParameters {
  /** 题目向量用途；它是唯一不走对话补全参数契约的用途。 */
  public static final String QUESTION_EMBEDDING_PURPOSE = "question_embedding";

  /** 走对话补全的用途，对照 Python {@code CHAT_PURPOSES}。 */
  public static final Set<String> CHAT_PURPOSES =
      Set.of(
          "question_split",
          "question_layout",
          "question_extract_vision",
          "question_extract_text",
          "question_recognize_independent",
          "question_recognition_compare",
          "question_recognition_recheck");

  /** {@code list_model_bindings} 返回的用途顺序，对照 Python 的 {@code [embedding, *CHAT_PURPOSES]}。 */
  public static final List<String> PURPOSES =
      List.of(
          QUESTION_EMBEDDING_PURPOSE,
          "question_split",
          "question_layout",
          "question_extract_vision",
          "question_extract_text",
          "question_recognize_independent",
          "question_recognition_compare",
          "question_recognition_recheck");

  /** 题目向量用途的维度固定值。 */
  private static final int EMBEDDING_DIMENSION = 1024;

  private static final ObjectMapper JSON = new ObjectMapper();

  private BindingParameters() {}

  /** 两个候选模型都校验不过：与 Python 的校验错同义，调用方按 500 处理。 */
  public static final class InvalidParameters extends RuntimeException {
    /** 消息只带用途，不带参数值，避免把配置内容带进错误体。 */
    public InvalidParameters(String purpose) {
      super("Binding parameters do not match any known shape for purpose " + purpose);
    }
  }

  /**
   * 按 Python 的两步投影参数；成功返回补全默认值后的对象，两个模型都不过时抛 {@link InvalidParameters}。
   *
   * @param purpose 绑定用途
   * @param stored 库里存的 JSONB 参数；null 与缺失都按空对象处理
   */
  public static JsonNode resolve(String purpose, JsonNode stored) {
    JsonNode filtered = filter(purpose, stored);
    JsonNode embedding = tryEmbedding(filtered);
    if (embedding != null) return embedding;
    JsonNode split = trySplit(filtered);
    if (split != null) return split;
    throw new InvalidParameters(purpose);
  }

  /** 第一步：对话补全用途只保留切题参数模型的字段，其余用途原样返回。 */
  private static JsonNode filter(String purpose, JsonNode stored) {
    ObjectNode source =
        stored != null && stored.isObject() ? (ObjectNode) stored : JSON.createObjectNode();
    if (!CHAT_PURPOSES.contains(purpose)) return source;
    ObjectNode kept = JSON.createObjectNode();
    for (String field : SPLIT_FIELDS) {
      if (source.has(field)) kept.set(field, source.get(field));
    }
    return kept;
  }

  /** 尝试按题目向量参数模型解析；任一约束不满足返回 null（交给下一个成员）。 */
  private static JsonNode tryEmbedding(JsonNode input) {
    if (!keysWithin(input, EMBEDDING_FIELDS)) return null;
    ObjectNode output = JSON.createObjectNode();
    if (!putInt(
        output, input, "dimension", EMBEDDING_DIMENSION, EMBEDDING_DIMENSION, EMBEDDING_DIMENSION))
      return null;
    if (!putLiteral(output, input, "encoding_format", "float")) return null;
    if (!putInt(output, input, "batch_size", 16, 1, 64)) return null;
    if (!putInt(output, input, "max_concurrency", 4, 1, 8)) return null;
    if (!putInt(output, input, "timeout_seconds", 30, 1, 300)) return null;
    if (!putInt(output, input, "max_attempts", 3, 1, 5)) return null;
    if (!putInt(output, input, "max_input_tokens", 8192, 256, 32768)) return null;
    if (!putInt(output, input, "batch_token_budget", 16384, 256, 131072)) return null;
    if (!putLiteral(output, input, "vector_text_version", "question-v1")) return null;
    if (!putText(output, input, "api_path", "/embeddings", 128)) return null;
    // 模型级校验：批量 token 预算不得小于单条输入上限。
    return output.get("batch_token_budget").asInt() >= output.get("max_input_tokens").asInt()
        ? output
        : null;
  }

  /** 尝试按切题参数模型解析；任一约束不满足返回 null。 */
  private static JsonNode trySplit(JsonNode input) {
    if (!keysWithin(input, SPLIT_FIELDS)) return null;
    ObjectNode output = JSON.createObjectNode();
    if (!putNumber(output, input, "temperature", 0.0, 0.0, 2.0, true)) return null;
    if (!putNumber(output, input, "top_p", 1.0, 0.0, 1.0, false)) return null;
    if (!putInt(output, input, "max_output_tokens", 4096, 256, 32768)) return null;
    if (!putInt(output, input, "timeout_seconds", 120, 5, 600)) return null;
    if (!putInt(output, input, "max_attempts", 2, 1, 5)) return null;
    if (!putInt(output, input, "max_input_chars", 24000, 1000, 200000)) return null;
    if (!putChoice(output, input, "response_format", "json_object", Set.of("json_object", "text")))
      return null;
    if (!putLiteral(output, input, "prompt_version", "split-v1")) return null;
    if (!putText(output, input, "api_path", "/chat/completions", 128)) return null;
    return output;
  }

  /** 输入键必须全部落在该模型的字段集内，否则 Pydantic 的 {@code extra="forbid"} 会拒绝。 */
  private static boolean keysWithin(JsonNode input, List<String> fields) {
    Set<String> allowed = new LinkedHashSet<>(fields);
    for (var names = input.fieldNames(); names.hasNext(); ) {
      if (!allowed.contains(names.next())) return false;
    }
    return true;
  }

  /** 整数字段：缺省补默认值，给了就必须是 JSON 整数且在闭区间内（Pydantic 的 strict int 不收浮点）。 */
  private static boolean putInt(
      ObjectNode output, JsonNode input, String field, int fallback, int min, int max) {
    if (!input.has(field)) {
      output.put(field, fallback);
      return true;
    }
    JsonNode value = input.get(field);
    if (!value.isIntegralNumber()) return false;
    int number = value.intValue();
    if (number < min || number > max) return false;
    output.put(field, number);
    return true;
  }

  /** 数值字段：strict 只收数字；{@code exclusiveMin} 为真表示下界取开区间。 */
  private static boolean putNumber(
      ObjectNode output,
      JsonNode input,
      String field,
      double fallback,
      double min,
      double max,
      boolean inclusiveMin) {
    if (!input.has(field)) {
      output.put(field, fallback);
      return true;
    }
    JsonNode value = input.get(field);
    if (!value.isNumber()) return false;
    double number = value.doubleValue();
    if (inclusiveMin ? number < min : number <= min) return false;
    if (number > max) return false;
    output.put(field, number);
    return true;
  }

  /** 字符串字段：缺省补默认值，给了就必须是长度受限的字符串。 */
  private static boolean putText(
      ObjectNode output, JsonNode input, String field, String fallback, int maxLength) {
    if (!input.has(field)) {
      output.put(field, fallback);
      return true;
    }
    JsonNode value = input.get(field);
    if (!value.isTextual() || value.textValue().length() > maxLength) return false;
    output.put(field, value.textValue());
    return true;
  }

  /** 固定取值的字符串字段。 */
  private static boolean putLiteral(
      ObjectNode output, JsonNode input, String field, String expected) {
    if (!input.has(field)) {
      output.put(field, expected);
      return true;
    }
    JsonNode value = input.get(field);
    if (!value.isTextual() || !expected.equals(value.textValue())) return false;
    output.put(field, value.textValue());
    return true;
  }

  /** 枚举取值的字符串字段。 */
  private static boolean putChoice(
      ObjectNode output, JsonNode input, String field, String fallback, Set<String> allowed) {
    if (!input.has(field)) {
      output.put(field, fallback);
      return true;
    }
    JsonNode value = input.get(field);
    if (!value.isTextual() || !allowed.contains(value.textValue())) return false;
    output.put(field, value.textValue());
    return true;
  }

  /** 题目向量参数模型的字段声明顺序。 */
  private static final List<String> EMBEDDING_FIELDS =
      List.of(
          "dimension",
          "encoding_format",
          "batch_size",
          "max_concurrency",
          "timeout_seconds",
          "max_attempts",
          "max_input_tokens",
          "batch_token_budget",
          "vector_text_version",
          "api_path");

  /** 切题参数模型的字段声明顺序。 */
  private static final List<String> SPLIT_FIELDS =
      List.of(
          "temperature",
          "top_p",
          "max_output_tokens",
          "timeout_seconds",
          "max_attempts",
          "max_input_chars",
          "response_format",
          "prompt_version",
          "api_path");
}
