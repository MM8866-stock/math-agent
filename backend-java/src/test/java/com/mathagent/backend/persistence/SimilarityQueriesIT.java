package com.mathagent.backend.persistence;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.mathagent.backend.support.IsolatedHttp;
import org.junit.jupiter.api.Test;

/**
 * S2-02 相似题查询的真实 HTTP 契约：只返回生效版本的向量，等距按 id 排序，其它版本被排除。
 *
 * <p>每个请求先取 Python 参考（18003）再取 Java 候选（18001），两侧 JSON 必须逐字节等价。
 */
class SimilarityQueriesIT {
  private static final String VERSION = "question-v1:binding:stage2-review";
  private static final String Q1 = "3c000000-0000-0000-0000-000000000101";
  private static final String Q2 = "3c000000-0000-0000-0000-000000000102";
  private static final String Q3 = "3c000000-0000-0000-0000-000000000103";
  private static final String Q4 = "3c000000-0000-0000-0000-000000000104";
  private static final String Q5 = "3c000000-0000-0000-0000-000000000105";
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void similarQuestionsExcludeOtherNamespaceAndTieBreakById() throws Exception {
    JsonNode body =
        http.both("/api/v1/questions/" + Q1 + "/similar", IsolatedHttp.CREATOR, "user", 200);
    assertEquals(VERSION, body.path("embedding_version").asText());
    assertEquals(2, body.path("items").size());
    JsonNode first = body.path("items").get(0);
    assertEquals(Q2, first.path("id").asText());
    assertEquals(2, first.path("question_number").asInt());
    assertEquals("proof", first.path("question_type").asText());
    assertEquals(0.0, first.path("similarity").asDouble(), 0.000001);
    assertFalse(first.path("structural_match").asBoolean());
    assertEquals(
        "subjective", first.path("differences").path("question_type").path("source").asText());
    assertEquals("proof", first.path("differences").path("question_type").path("target").asText());
    assertFalse(first.path("differences").path("has_options").asBoolean());
    assertEquals(0, first.path("paper_count").asInt());
    JsonNode second = body.path("items").get(1);
    assertEquals(Q3, second.path("id").asText());
    assertEquals(0.0, second.path("similarity").asDouble(), 0.000001);
    assertTrue(second.path("structural_match").asBoolean());
    assertTrue(second.path("differences").path("question_type").isNull());
    assertTrue(second.path("differences").path("has_options").asBoolean());
    // Q4 使用另一个 embedding_version，必须被排除；Q1 自身也不返回。
    assertFalse(ids(body).contains(Q4));
    assertFalse(ids(body).contains(Q1));
  }

  @Test
  void similarLimitTruncatesWithoutChangingOrder() throws Exception {
    JsonNode body =
        http.both(
            "/api/v1/questions/" + Q1 + "/similar?limit=1", IsolatedHttp.CREATOR, "user", 200);
    assertEquals(1, body.path("items").size());
    assertEquals(Q2, body.path("items").get(0).path("id").asText());
    assertEquals(VERSION, body.path("embedding_version").asText());
  }

  @Test
  void similarSourceWithoutEmbeddingReturnsEmpty() throws Exception {
    JsonNode body =
        http.both("/api/v1/questions/" + Q5 + "/similar", IsolatedHttp.CREATOR, "user", 200);
    assertEquals(0, body.path("items").size());
    assertTrue(body.path("embedding_version").isNull());
    assertTrue(body.path("error").isMissingNode());
  }

  @Test
  void similarSourceWithOtherVersionReturnsEmpty() throws Exception {
    JsonNode body =
        http.both("/api/v1/questions/" + Q4 + "/similar", IsolatedHttp.CREATOR, "user", 200);
    assertEquals(0, body.path("items").size());
    assertTrue(body.path("embedding_version").isNull());
  }

  /** 提取 items 中的 id 列表。 */
  private java.util.List<String> ids(JsonNode value) {
    var ids = new java.util.ArrayList<String>();
    value.path("items").forEach(item -> ids.add(item.path("id").asText()));
    return ids;
  }
}
