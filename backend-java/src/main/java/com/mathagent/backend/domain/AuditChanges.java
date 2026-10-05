/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/domain/AuditChanges.java）。 */
package com.mathagent.backend.domain;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.fasterxml.jackson.databind.node.TextNode;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;

/**
 * 审计 changes 负载的规范化，对照 Python {@code app/services/audit.py} 的 {@code _sanitize_mapping}。
 *
 * <p>审计内容是对外可读的（题目/试卷详情会返回 {@code changes}），因此不能把任意长度文本原样写库：超过 1000 个字符的字符串 必须转成 {@code {preview,
 * sha256, length}} 摘要。Java 侧此前只做了 JSON 编码，短文本恰好与 Python 一致， 长文本会分叉。
 */
public final class AuditChanges {
  private AuditChanges() {}

  /** 与 Python {@code _MAX_TEXT_LENGTH} 一致。 */
  private static final int MAX_TEXT_LENGTH = 1000;

  /** 与 Python {@code _MAX_NESTING_DEPTH} 一致。 */
  private static final int MAX_NESTING_DEPTH = 10;

  private static final ObjectMapper JSON = new ObjectMapper();

  /**
   * 把「字段 → {old, new}」的变更表编码成可写入 jsonb 的文本。
   *
   * <p>键按字典序输出、超长字符串摘要化；对象键的最终顺序由 PostgreSQL jsonb 规范化，因此这里只需保证内容一致。
   */
  /**
   * 对照 Python {@code build_changes}：逐字段比较，只保留变化的项，每项是 {@code {old, new}}。
   *
   * <p>字段按字典序排列，缺失的一侧记 null —— Python 用 {@code _MISSING} 哨兵区分「缺失」与「显式 null」， 但落到输出上两者都是
   * null，因此这里不区分。
   */
  public static Map<String, Object> diff(Map<String, Object> old, Map<String, Object> updated) {
    Set<String> fields = new TreeSet<>();
    if (old != null) fields.addAll(old.keySet());
    if (updated != null) fields.addAll(updated.keySet());
    Map<String, Object> changes = new LinkedHashMap<>();
    for (String field : fields) {
      Object oldValue = old == null ? null : old.get(field);
      Object newValue = updated == null ? null : updated.get(field);
      if (Objects.equals(oldValue, newValue)) continue;
      Map<String, Object> change = new LinkedHashMap<>();
      change.put("old", oldValue);
      change.put("new", newValue);
      changes.put(field, change);
    }
    return changes;
  }

  public static String encode(Map<String, Object> changes) {
    try {
      return JSON.writeValueAsString(sanitize(JSON.valueToTree(changes), 0));
    } catch (JsonProcessingException error) {
      throw new IllegalStateException("AUDIT_ENCODE_FAILED");
    }
  }

  private static JsonNode sanitize(JsonNode node, int depth) {
    if (depth > MAX_NESTING_DEPTH) throw new IllegalStateException("AUDIT_PAYLOAD_TOO_DEEP");
    if (node == null || node.isNull()) return JSON.nullNode();
    if (node.isTextual()) return summarize(node.asText());
    if (node.isNumber() || node.isBoolean()) return node;
    if (node.isArray()) {
      ArrayNode output = JSON.createArrayNode();
      node.forEach(item -> output.add(sanitize(item, depth + 1)));
      return output;
    }
    if (node.isObject()) {
      TreeMap<String, JsonNode> sorted = new TreeMap<>();
      node.fields().forEachRemaining(entry -> sorted.put(entry.getKey(), entry.getValue()));
      ObjectNode output = JSON.createObjectNode();
      sorted.forEach((key, value) -> output.set(key, sanitize(value, depth + 1)));
      return output;
    }
    return node;
  }

  /** 对照 Python {@code _summarize_text}：超过上限时换成预览、摘要与原始长度。 */
  private static JsonNode summarize(String value) {
    int length = value.codePointCount(0, value.length());
    if (length <= MAX_TEXT_LENGTH) return TextNode.valueOf(value);
    int previewEnd = value.offsetByCodePoints(0, MAX_TEXT_LENGTH);
    ObjectNode output = JSON.createObjectNode();
    output.put("preview", value.substring(0, previewEnd));
    output.put("sha256", sha256(value));
    output.put("length", length);
    return output;
  }

  private static String sha256(String value) {
    try {
      byte[] hashed =
          MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.UTF_8));
      List<String> parts = new ArrayList<>();
      for (byte item : hashed) parts.add(String.format("%02x", item));
      return String.join("", parts);
    } catch (NoSuchAlgorithmException error) {
      throw new IllegalStateException("SHA_256_UNAVAILABLE");
    }
  }
}
