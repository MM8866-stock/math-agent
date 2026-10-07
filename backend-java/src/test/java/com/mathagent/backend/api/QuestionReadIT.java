package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Map;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import org.junit.jupiter.api.Test;

/**
 * S2-01 题目/试卷关联读的真实 HTTP 契约。
 *
 * <p>每个请求先取 Python 参考（18003）再取 Java 候选（18001），两侧 JSON 必须逐字节等价；因此参考实现给出的期望值就是共同基线，不允许用 Java 输出反推期望。
 */
class QuestionReadIT {
  private static final String Q1 = "30000000-0000-0000-0000-000000000101";
  private static final String Q2 = "30000000-0000-0000-0000-000000000102";
  private static final String P1 = "20000000-0000-0000-0000-000000000101";
  private static final String P2 = "20000000-0000-0000-0000-000000000102";
  private static final String P3 = "20000000-0000-0000-0000-000000000103";
  private static final String ABSENT = "30000000-0000-0000-0000-000000000099";
  private static final String JOB = "50000000-0000-0000-0000-000000000101";
  private static final String AUDIT_REVIEWED = "80000000-0000-0000-0000-000000000102";
  private static final String AUDIT_UPDATED = "80000000-0000-0000-0000-000000000101";
  private static final String DISPLAY_STEM = "已知 a、b 为实数，求 a+b 的值。";
  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();

  @Test
  void listFiltersBySourceYearWithoutDuplicatingSharedQuestion() throws Exception {
    JsonNode body = get("/api/v1/questions?exam_year=2025", true, 200);
    assertEquals(1, body.path("total").asInt());
    assertEquals(1, body.path("page").asInt());
    assertEquals(20, body.path("page_size").asInt());
    assertEquals(1, body.path("items").size());
    assertEquals(List.of(Q1), ids(body));
    JsonNode item = body.path("items").get(0);
    assertEquals(1, item.path("question_number").asInt());
    assertEquals("subjective", item.path("question_type").asText());
    assertEquals(DISPLAY_STEM, item.path("stem_text").asText());
    assertEquals("active", item.path("quality_status").asText());
    assertEquals(1, item.path("version").asInt());
    // 同一题关联两份 exam_year=2025 的试卷：EXISTS 语义只返回一次，paper_count 仍如实计数。
    assertEquals(3, item.path("paper_count").asInt());
    assertTrue(item.path("created_at").asText().startsWith("2026-03-01T00:00:00"));
    assertTrue(body.path("error").isMissingNode());
  }

  @Test
  void keywordMatchesIdentityNumberAndTextAndWildcardIsLiteral() throws Exception {
    JsonNode byNumber = get("/api/v1/questions?q=1", true, 200);
    assertEquals(1, byNumber.path("total").asInt());
    assertEquals(List.of(Q1), ids(byNumber));
    assertEquals(1, byNumber.path("items").get(0).path("question_number").asInt());
    JsonNode byText = get("/api/v1/questions?q=" + encode("整除"), true, 200);
    assertEquals(1, byText.path("total").asInt());
    assertEquals(List.of(Q2), ids(byText));
    JsonNode wildcard = get("/api/v1/questions?q=%25", true, 200);
    assertEquals(0, wildcard.path("total").asInt());
    assertEquals(0, wildcard.path("items").size());
    JsonNode absent = get("/api/v1/questions?q=absent", true, 200);
    assertEquals(0, absent.path("total").asInt());
    assertEquals(0, absent.path("items").size());
  }

  @Test
  void detailStripsOriginalNumberAndKeepsNullableFields() throws Exception {
    JsonNode body = get("/api/v1/questions/" + Q1, true, 200);
    assertEquals(Q1, body.path("id").asText());
    assertEquals(1, body.path("question_number").asInt());
    assertEquals(DISPLAY_STEM, body.path("stem_text").asText());
    assertFalse(body.path("stem_text").asText().startsWith("3."));
    assertEquals(3, body.path("paper_count").asInt());
    assertEquals(1, body.path("version").asInt());
    assertEquals("math", body.path("subject").asText());
    assertEquals("active", body.path("quality_status").asText());
    assertEquals("答案不唯一。", body.path("answer_text").asText());
    assertEquals("取 a=2、b=3 可得 a+b=5。", body.path("solution_text").asText());
    assertEquals(
        "0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f",
        body.path("content_fingerprint").asText());
    for (String pointer :
        List.of(
            "/options_json",
            "/formulas",
            "/stage",
            "/grade",
            "/difficulty_score",
            "/difficulty_label")) {
      assertFalse(body.at(pointer).isMissingNode(), pointer);
      assertTrue(body.at(pointer).isNull(), pointer);
    }
    assertTrue(body.path("knowledge_points").isObject());
    JsonNode figures = body.path("figures");
    assertEquals(3, figures.size());
    assertEquals(
        "70000000-0000-0000-0000-000000000101", figures.get(0).path("artifact_id").asText());
    assertEquals("parity/figures/q1-stem.png", figures.get(0).path("path").asText());
    assertEquals("stem", figures.get(0).path("role").asText());
    assertEquals("solution", figures.get(1).path("role").asText());
    assertEquals(
        "70000000-0000-0000-0000-000000000103", figures.get(2).path("artifact_id").asText());
    assertFalse(figures.get(2).has("role"));
  }

  @Test
  void questionPapersOrderNullExamYearLast() throws Exception {
    JsonNode body = get("/api/v1/questions/" + Q1 + "/papers", true, 200);
    assertEquals(3, body.path("items").size());
    JsonNode first = body.path("items").get(0);
    assertEquals(P1, first.path("paper_id").asText());
    assertEquals("S2-01 契约试卷甲", first.path("paper_title").asText());
    assertEquals(1, first.path("source_order").asInt());
    assertEquals("3", first.path("question_no").asText());
    assertEquals("2025年北京高考", first.path("source_citation").asText());
    assertEquals(2025, first.path("exam_year").asInt());
    assertEquals("北京", first.path("region").asText());
    assertEquals("高考", first.path("exam_type").asText());
    JsonNode second = body.path("items").get(1);
    assertEquals(P2, second.path("paper_id").asText());
    assertEquals("2025年上海模拟", second.path("source_citation").asText());
    JsonNode third = body.path("items").get(2);
    assertEquals(P3, third.path("paper_id").asText());
    for (String pointer : List.of("/exam_year", "/region", "/exam_type", "/source_citation")) {
      assertFalse(third.at(pointer).isMissingNode(), pointer);
      assertTrue(third.at(pointer).isNull(), pointer);
    }
  }

  @Test
  void paperQuestionsListIsOrderedAndNormalized() throws Exception {
    JsonNode body = get("/api/v1/papers/" + P1 + "/questions", true, 200);
    assertEquals(1, body.path("items").size());
    JsonNode item = body.path("items").get(0);
    assertEquals(Q1, item.path("question_id").asText());
    assertEquals(1, item.path("question_number").asInt());
    assertEquals(1, item.path("source_order").asInt());
    assertEquals("3", item.path("question_no").asText());
    assertEquals("subjective", item.path("question_type").asText());
    assertEquals(DISPLAY_STEM, item.path("stem_text").asText());
    assertEquals("active", item.path("quality_status").asText());
    for (String pointer :
        List.of("/candidate_id", "/candidate_status", "/duplicate_of_question_id")) {
      assertFalse(item.at(pointer).isMissingNode(), pointer);
      assertTrue(item.at(pointer).isNull(), pointer);
    }
  }

  @Test
  void paperProcessingHistoryMarksCurrentResult() throws Exception {
    JsonNode body = get("/api/v1/papers/" + P1 + "/processing-history", true, 200);
    assertEquals(1, body.path("items").size());
    JsonNode item = body.path("items").get(0);
    assertEquals(JOB, item.path("id").asText());
    assertEquals("initial_import", item.path("job_type").asText());
    assertEquals("succeeded", item.path("status").asText());
    assertEquals("embedding", item.path("stage").asText());
    assertEquals(1.0, item.path("progress").asDouble());
    assertTrue(item.path("is_current_result").asBoolean());
    assertTrue(item.path("error_code").isNull());
    assertTrue(item.path("parent_job_id").isNull());
    assertTrue(item.path("started_at").asText().startsWith("2026-03-01T00:01:00"));
    assertTrue(item.path("finished_at").asText().startsWith("2026-03-01T00:02:00"));
    assertTrue(item.path("created_at").asText().startsWith("2026-03-01T00:00:00"));
  }

  @Test
  void paperAuditEventsAreNewestFirst() throws Exception {
    JsonNode body = get("/api/v1/papers/" + P1 + "/audit-events", true, 200);
    assertEquals(2, body.path("items").size());
    assertEquals(AUDIT_REVIEWED, body.path("items").get(0).path("id").asText());
    assertEquals("reviewed", body.path("items").get(0).path("action").asText());
    assertEquals(AUDIT_UPDATED, body.path("items").get(1).path("id").asText());
    assertEquals("updated", body.path("items").get(1).path("action").asText());
    assertEquals(
        3, body.path("items").get(1).path("changes").path("paper_count").path("to").asInt());
  }

  @Test
  void questionAuditEventsBreakSameTimestampByIdDescending() throws Exception {
    JsonNode body = get("/api/v1/questions/" + Q1 + "/audit-events", true, 200);
    assertEquals(2, body.path("items").size());
    JsonNode newest = body.path("items").get(0);
    assertEquals(AUDIT_REVIEWED, newest.path("id").asText());
    assertEquals("reviewed", newest.path("action").asText());
    assertEquals("S2-01 契约样本复核", newest.path("reason").asText());
    assertEquals("manual", newest.path("evidence").path("source").asText());
    assertTrue(newest.path("actor_role").isNull());
    assertTrue(newest.path("changes").isNull());
    JsonNode older = body.path("items").get(1);
    assertEquals(AUDIT_UPDATED, older.path("id").asText());
    assertEquals("updated", older.path("action").asText());
    assertEquals("user", older.path("actor_role").asText());
    assertEquals(2, older.path("changes").path("paper_count").path("from").asInt());
    assertTrue(older.path("evidence").isNull());
    assertTrue(older.path("reason").isNull());
    // 同一 created_at：只能按 id DESC 打破并列。
    assertEquals(newest.path("created_at").asText(), older.path("created_at").asText());
  }

  @Test
  void missingQuestionAndMissingIdentityAreExplicit() throws Exception {
    JsonNode missing = get("/api/v1/questions/" + ABSENT, true, 404);
    assertEquals("RESOURCE_NOT_FOUND", missing.path("error").path("code").asText());
    JsonNode missingPapers = get("/api/v1/questions/" + ABSENT + "/papers", true, 404);
    assertEquals("RESOURCE_NOT_FOUND", missingPapers.path("error").path("code").asText());
    for (String path :
        List.of(
            "/api/v1/questions",
            "/api/v1/questions/" + Q1,
            "/api/v1/questions/" + Q1 + "/papers",
            "/api/v1/questions/" + Q1 + "/audit-events")) {
      assertEquals(
          "INVALID_TOKEN", get(path, false, 401).path("error").path("code").asText(), path);
    }
  }

  /** 提取 items 中的 id 列表。 */
  private List<String> ids(JsonNode value) {
    var ids = new ArrayList<String>();
    value.path("items").forEach(item -> ids.add(item.path("id").asText()));
    return ids;
  }

  /** 对查询值做 URL 编码。 */
  private static String encode(String value) {
    return java.net.URLEncoder.encode(value, StandardCharsets.UTF_8).replace("+", "%20");
  }

  /** Python 参考先确认，Java 候选必须给出同一个 JSON；返回参考体供逐字段断言。 */
  private JsonNode get(String path, boolean auth, int status) throws Exception {
    JsonNode reference = null;
    for (int port : new int[] {18003, 18001}) {
      var request =
          HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
              .timeout(Duration.ofSeconds(20));
      if (auth) request.header("Authorization", "Bearer " + token());
      var response = client.send(request.GET().build(), HttpResponse.BodyHandlers.ofString());
      assertEquals(status, response.statusCode(), "port=" + port + " path=" + path);
      var body = mapper.readTree(response.body());
      if (reference != null) assertEquals(reference, body, "Python/Java path=" + path);
      reference = body;
    }
    assertNotNull(reference);
    return reference;
  }

  /** 用 JWT_SECRET 签发本次请求的测试令牌。 */
  private String token() throws Exception {
    String secret = System.getenv("JWT_SECRET");
    if (secret == null || secret.length() < 32)
      throw new IllegalStateException("ISOLATED_JWT_REQUIRED");
    var encoder = Base64.getUrlEncoder().withoutPadding();
    String header = encoder.encodeToString("{\"alg\":\"HS256\"}".getBytes(StandardCharsets.UTF_8));
    String payload =
        encoder.encodeToString(
            mapper.writeValueAsBytes(
                Map.of(
                    "user_id", "11111111-1111-1111-1111-111111111111",
                    "role", "user",
                    "exp", Instant.now().plusSeconds(300).getEpochSecond())));
    var mac = Mac.getInstance("HmacSHA256");
    mac.init(new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
    String input = header + "." + payload;
    return input
        + "."
        + encoder.encodeToString(mac.doFinal(input.getBytes(StandardCharsets.UTF_8)));
  }
}
