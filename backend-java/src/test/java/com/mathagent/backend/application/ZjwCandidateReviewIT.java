package com.mathagent.backend.application;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.support.IsolatedHttp;
import com.mathagent.backend.support.IsolatedPostgres;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.UUID;
import org.junit.jupiter.api.Test;

/**
 * J2-3 组卷网逐题候选的写路径契约。
 *
 * <p>夹具 {@code stage2-zjw-review-v1} 的候选来自 {@code zjw-question-llm-v1} 流水线，材料包在 {@code
 * stage_outputs.zjw_questions} 里。J2-3 要求**保留组卷网的人工内容确认与人工重复关联**， 因此这四个入口都不能再一律拒绝 —— 但 MinerU
 * 候选仍应维持拒绝（那部分确实未做，且不在本期范围）。
 */
class ZjwCandidateReviewIT {
  /** 四个候选各供一条写路径用例：共用会让先跑的用例改掉状态，后跑的就失败。 */
  private static final String EDIT = "4c000000-0000-0000-0000-000000000501";

  private static final String REJECT = "4c000000-0000-0000-0000-000000000502";
  private static final String LINK = "4c000000-0000-0000-0000-000000000503";
  private static final String APPROVE = "4c000000-0000-0000-0000-000000000504";

  /** 夹具里的既有正式题，供人工重复关联指向。 */
  private static final String FORMAL = "30000000-0000-0000-0000-000000000501";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void zjwCandidateCanBeEdited() throws Exception {
    JsonNode body =
        send(
            "PATCH",
            "/api/v1/question-candidates/" + EDIT,
            "{\"version\":"
                + version(new IsolatedPostgres(), EDIT)
                + ",\"stem_text\":\"人工确认后的题干\"}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals(EDIT, body.path("id").asText());
    assertEquals("人工确认后的题干", body.path("stem_text").asText());
  }

  @Test
  void zjwCandidateCanBeRejected() throws Exception {
    JsonNode body =
        send(
            "POST",
            "/api/v1/question-candidates/" + REJECT + "/reject",
            "{\"version\":"
                + version(new IsolatedPostgres(), REJECT)
                + ",\"reason\":\"J2-3 契约样本\"}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals("rejected", body.path("status").asText());
  }

  @Test
  void zjwCandidateCanBeLinkedToADuplicate() throws Exception {
    JsonNode body =
        send(
            "POST",
            "/api/v1/question-candidates/" + LINK + "/link-duplicate",
            "{\"version\":"
                + version(new IsolatedPostgres(), LINK)
                + ",\"question_id\":\""
                + FORMAL
                + "\"}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals("duplicate", body.path("status").asText());
  }

  @Test
  void zjwCandidateCanBeApproved() throws Exception {
    var db = new IsolatedPostgres();
    int before = rows(db, "questions");
    JsonNode body =
        send(
            "POST",
            "/api/v1/question-candidates/" + APPROVE + "/approve",
            "{\"version\":" + version(db, APPROVE) + "}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    // approve 返回的是扁平的正式题 DTO，不是 {candidate: …} 包装。
    assertTrue(body.path("id").asText().length() > 0, body.toString());
    assertEquals("active", body.path("quality_status").asText());
    assertEquals(before + 1, rows(db, "questions"));
  }

  /** 发一次真实 HTTP 请求，返回响应体。 */
  private JsonNode send(
      String method, String path, String json, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + IsolatedHttp.JAVA + path))
            .timeout(Duration.ofSeconds(20))
            .header("Authorization", "Bearer " + http.token(userId, role))
            .header("Content-Type", "application/json")
            .method(method, HttpRequest.BodyPublishers.ofString(json))
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
  }

  private int version(IsolatedPostgres db, String candidateId) throws Exception {
    try (var connection = db.connect();
        var statement =
            connection.prepareStatement("SELECT version FROM question_candidates WHERE id = ?")) {
      statement.setObject(1, UUID.fromString(candidateId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  private int rows(IsolatedPostgres db, String table) throws Exception {
    try (var connection = db.connect();
        var statement = connection.createStatement();
        var rows = statement.executeQuery("SELECT count(*) FROM " + table)) {
      assertTrue(rows.next());
      return rows.getInt(1);
    }
  }
}
