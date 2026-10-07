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
import java.sql.PreparedStatement;
import java.time.Duration;
import java.util.UUID;
import org.junit.jupiter.api.Test;

/**
 * S2-05 批量审核的真实 HTTP 契约：全批原子性。
 *
 * <p>写请求只打 Java 候选（18001）。批量语义的核心是「任一条不合格整批回滚」：断言失败时其它候选的 版本、状态与审计必须与请求前完全一致。
 */
class BatchReviewIT {
  private static final String BATCH = "/api/v1/reviews/batch";

  /**
   * 批审核专用候选（论文 108 / job 108）。
   *
   * <p>它与 {@code CandidateReviewIT} 用的候选分属不同试卷 —— 两个类都会改状态，共用一行时谁先跑谁赢。 论文 108 上另有一条占住来源序号 1
   * 的历史关联，批准时按 DUPLICATE_PUBLISH 失败，整批回滚。
   */
  private static final String LEGACY = "4c000000-0000-0000-0000-000000000111";

  private static final String MINERU = "4c000000-0000-0000-0000-000000000102";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void batchWithStaleItemRollsBackEverything() throws Exception {
    var db = new IsolatedPostgres();
    int legacyVersion = candidateVersion(db, LEGACY);
    int legacyAudits = candidateAudits(db, LEGACY);
    // 第二项版本陈旧：第一阶段就应失败，第一项不得被改动。
    JsonNode body =
        send(
            "POST",
            BATCH,
            "{\"action\":\"reject\",\"items\":[{\"id\":\""
                + LEGACY
                + "\",\"version\":"
                + legacyVersion
                + "},{\"id\":\""
                + MINERU
                + "\",\"version\":"
                + (candidateVersion(db, MINERU) + 98)
                + "}]}",
            IsolatedHttp.CREATOR,
            "user",
            409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals(legacyVersion, candidateVersion(db, LEGACY));
    assertEquals("review_required", candidateStatus(db, LEGACY));
    assertEquals(legacyAudits, candidateAudits(db, LEGACY));
  }

  @Test
  void batchRejectsDuplicateCandidateIds() throws Exception {
    var db = new IsolatedPostgres();
    int legacyAudits = candidateAudits(db, LEGACY);
    JsonNode body =
        send(
            "POST",
            BATCH,
            "{\"action\":\"reject\",\"items\":[{\"id\":\""
                + LEGACY
                + "\",\"version\":1},{\"id\":\""
                + LEGACY
                + "\",\"version\":1}]}",
            IsolatedHttp.CREATOR,
            "user",
            400);
    assertEquals("VALIDATION_ERROR", body.path("error").path("code").asText());
    assertEquals("Duplicate candidate IDs", body.path("error").path("message").asText());
    assertEquals("review_required", candidateStatus(db, LEGACY));
    assertEquals(legacyAudits, candidateAudits(db, LEGACY));
  }

  @Test
  void batchDeleteRequiresAdmin() throws Exception {
    var db = new IsolatedPostgres();
    JsonNode body =
        send(
            "POST",
            BATCH,
            "{\"action\":\"delete\",\"items\":[{\"id\":\""
                + LEGACY
                + "\",\"version\":"
                + candidateVersion(db, LEGACY)
                + "}]}",
            IsolatedHttp.CREATOR,
            "user",
            403);
    assertEquals("PERMISSION_DENIED", body.path("error").path("code").asText());
    assertEquals("Administrator permission required", body.path("error").path("message").asText());
    assertEquals("review_required", candidateStatus(db, LEGACY));
  }

  @Test
  void batchRejectMarksEveryCandidate() throws Exception {
    var db = new IsolatedPostgres();
    JsonNode body =
        send(
            "POST",
            BATCH,
            "{\"action\":\"reject\",\"items\":[{\"id\":\""
                + LEGACY
                + "\",\"version\":"
                + candidateVersion(db, LEGACY)
                + "}],\"reason\":\"S2-05 契约样本\"}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals("reject", body.path("action").asText());
    assertEquals(1, body.path("processed").asInt());
    assertEquals("rejected", candidateStatus(db, LEGACY));
    assertEquals(1, auditsFor(db, "review.rejected", LEGACY));
  }

  @Test
  void batchApproveStaysAtomicWhenPublishConflicts() throws Exception {
    var db = new IsolatedPostgres();
    int questionsBefore = rows(db, "questions");
    // 夹具里该候选的来源序号已被一条历史关联占用，发布阶段按 DUPLICATE_PUBLISH 失败，整批回滚。
    JsonNode body =
        send(
            "POST",
            BATCH,
            "{\"action\":\"approve\",\"items\":[{\"id\":\""
                + LEGACY
                + "\",\"version\":"
                + candidateVersion(db, LEGACY)
                + "}]}",
            IsolatedHttp.CREATOR,
            "user",
            409);
    assertEquals("DUPLICATE_PUBLISH", body.path("error").path("code").asText());
    assertEquals(questionsBefore, rows(db, "questions"));
    assertEquals("review_required", candidateStatus(db, LEGACY));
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

  private int candidateVersion(IsolatedPostgres db, String candidateId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement("SELECT version FROM question_candidates WHERE id = ?")) {
      statement.setObject(1, UUID.fromString(candidateId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  private String candidateStatus(IsolatedPostgres db, String candidateId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement(
                "SELECT status::text FROM question_candidates WHERE id = ?")) {
      statement.setObject(1, UUID.fromString(candidateId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getString(1);
      }
    }
  }

  private int candidateAudits(IsolatedPostgres db, String candidateId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement(
                "SELECT count(*) FROM audit_events WHERE candidate_id = ?")) {
      statement.setObject(1, UUID.fromString(candidateId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  /** 该候选上某动作的审计条数；按候选限定，避免与同库内其它审核用例互相踩。 */
  private int auditsFor(IsolatedPostgres db, String action, String candidateId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement(
                "SELECT count(*) FROM audit_events WHERE action = ? AND candidate_id = ?")) {
      statement.setString(1, action);
      statement.setObject(2, UUID.fromString(candidateId));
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
