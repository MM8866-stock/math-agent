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
 * S2-04 候选题写路径的真实 HTTP 契约：编辑、批准、重复关联与驳回。
 *
 * <p>写请求只打 Java 候选（18001）：两端共用同一库，若对同一行先后写入，第二端会读到已改状态而必然冲突。 读请求走 {@link IsolatedHttp#both}
 * 同时校验两端投影一致，并用只读连接独立读回正式题、关联与审计。
 */
class CandidateReviewIT {
  /** legacy 待审候选（无 MinerU 证据，走普通批准路径）。 */
  private static final String LEGACY = "4c000000-0000-0000-0000-000000000101";

  /** MinerU 初始候选，创建者可见。 */
  private static final String MINERU = "4c000000-0000-0000-0000-000000000102";

  /** 已关联暂定正式题的候选。 */
  private static final String LINKED = "4c000000-0000-0000-0000-000000000110";

  /** 他人创建的候选。 */
  private static final String OTHER = "4c000000-0000-0000-0000-000000000107";

  /** 已取消任务的候选。 */
  private static final String CANCELLED = "4c000000-0000-0000-0000-000000000104";

  /** 重复关联的目标正式题。 */
  private static final String Q1 = "3c000000-0000-0000-0000-000000000101";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void patchCandidateStemTextBumpsVersion() throws Exception {
    var db = new IsolatedPostgres();
    int current = currentCandidateVersion(LEGACY);
    int auditsBefore = candidateAudits(db, LEGACY);
    JsonNode body =
        send(
            "PATCH",
            "/api/v1/question-candidates/" + LEGACY,
            "{\"version\":" + currentCandidateVersion(LEGACY) + ",\"stem_text\":\"1. 更新后的候选题干。\"}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals(LEGACY, body.path("id").asText());
    assertEquals(current + 1, body.path("version").asInt());
    assertEquals("1. 更新后的候选题干。", body.path("stem_text").asText());
    assertEquals(current + 1, candidateVersion(db, LEGACY));
    assertEquals(auditsBefore + 1, candidateAudits(db, LEGACY));
    // 写后状态两端投影一致。
    assertEquals(
        "1. 更新后的候选题干。",
        http.both(
                "/api/v1/question-candidates/" + LEGACY + "/review-context",
                IsolatedHttp.CREATOR,
                "user",
                200)
            .path("candidate")
            .path("stem_text")
            .asText());
  }

  @Test
  void patchCandidateWithStaleVersionIsRejected() throws Exception {
    var db = new IsolatedPostgres();
    int before = candidateVersion(db, MINERU);
    int current = currentCandidateVersion(LEGACY);
    int auditsBefore = candidateAudits(db, LEGACY);
    JsonNode body =
        send(
            "PATCH",
            "/api/v1/question-candidates/" + LEGACY,
            "{\"version\":" + (currentCandidateVersion(LEGACY) + 98) + ",\"stem_text\":\"不应写入\"}",
            IsolatedHttp.CREATOR,
            "user",
            409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals(current, candidateVersion(db, LEGACY));
    assertEquals(auditsBefore, candidateAudits(db, LEGACY));
  }

  @Test
  void patchOtherUsersCandidateIsDenied() throws Exception {
    var db = new IsolatedPostgres();
    int before = candidateVersion(db, OTHER);
    JsonNode body =
        send(
            "PATCH",
            "/api/v1/question-candidates/" + OTHER,
            "{\"version\":1,\"stem_text\":\"越权写入\"}",
            IsolatedHttp.CREATOR,
            "user",
            403);
    assertEquals("PERMISSION_DENIED", body.path("error").path("code").asText());
    assertEquals(before, candidateVersion(db, OTHER));
  }

  @Test
  void approveLegacyCandidateCreatesFormalQuestionAndRelation() throws Exception {
    var db = new IsolatedPostgres();
    int questionsBefore = rows(db, "questions");
    int relationsBefore = rows(db, "paper_questions");
    JsonNode body =
        send(
            "POST",
            "/api/v1/question-candidates/" + LEGACY + "/approve",
            "{\"version\":" + currentCandidateVersion(LEGACY) + "}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals("active", body.path("quality_status").asText());
    assertTrue(body.path("id").asText().length() == 36, body.path("id").asText());
    // 批准新增一道正式题与一条试卷关联，并留下审核审计。
    assertEquals(questionsBefore + 1, rows(db, "questions"));
    assertEquals(relationsBefore + 1, rows(db, "paper_questions"));
    assertEquals(1, policyAuditsFor(db, "question_candidate", "review.approved"));
    // 候选本身转为已批准。
    assertEquals(
        "approved",
        http.both(
                "/api/v1/question-candidates/" + LEGACY + "/review-context",
                IsolatedHttp.CREATOR,
                "user",
                200)
            .path("candidate")
            .path("status")
            .asText());
  }

  @Test
  void approveWithStaleVersionIsRejected() throws Exception {
    var db = new IsolatedPostgres();
    int questionsBefore = rows(db, "questions");
    JsonNode body =
        send(
            "POST",
            "/api/v1/question-candidates/" + LEGACY + "/approve",
            "{\"version\":" + (currentCandidateVersion(LEGACY) + 98) + "}",
            IsolatedHttp.CREATOR,
            "user",
            409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals(questionsBefore, rows(db, "questions"));
  }

  @Test
  void approveCancelledJobCandidateIsRejected() throws Exception {
    var db = new IsolatedPostgres();
    int questionsBefore = rows(db, "questions");
    JsonNode body =
        send(
            "POST",
            "/api/v1/question-candidates/" + CANCELLED + "/approve",
            "{\"version\":1}",
            IsolatedHttp.ADMIN,
            "admin",
            422);
    assertEquals("DRAFT_NOT_PUBLISHABLE", body.path("error").path("code").asText());
    assertEquals(questionsBefore, rows(db, "questions"));
  }

  @Test
  void linkDuplicateMarksCandidate() throws Exception {
    var db = new IsolatedPostgres();
    JsonNode body =
        send(
            "POST",
            "/api/v1/question-candidates/" + LEGACY + "/link-duplicate",
            "{\"version\":" + currentCandidateVersion(LEGACY) + ",\"question_id\":\"" + Q1 + "\"}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals(LEGACY, body.path("id").asText());
    assertEquals("duplicate", body.path("status").asText());
    assertEquals(Q1, body.path("duplicate_of_question_id").asText());
    assertEquals("duplicate", candidateStatus(db, LEGACY));
  }

  @Test
  void rejectRecordsReason() throws Exception {
    var db = new IsolatedPostgres();
    JsonNode body =
        send(
            "POST",
            "/api/v1/question-candidates/" + LEGACY + "/reject",
            "{\"version\":"
                + currentCandidateVersion(LEGACY)
                + ",\"reason\":\"S2-04 契约样本：题干与来源不符\"}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals(LEGACY, body.path("id").asText());
    assertEquals("rejected", body.path("status").asText());
    assertEquals("rejected", candidateStatus(db, LEGACY));
    assertEquals(1, policyAuditsFor(db, "question_candidate", "review.rejected"));
  }

  /** 发一次真实 HTTP 请求（读与写都用它），返回响应体。 */
  private JsonNode send(
      String method, String path, String json, String userId, String role, int status)
      throws Exception {
    var builder =
        HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + IsolatedHttp.JAVA + path))
            .timeout(Duration.ofSeconds(20))
            .header("Authorization", "Bearer " + http.token(userId, role));
    if (json == null) {
      builder.GET();
    } else {
      builder
          .header("Content-Type", "application/json")
          .method(method, HttpRequest.BodyPublishers.ofString(json));
    }
    var response = client.send(builder.build(), HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
  }

  /**
   * 读候选当前版本。
   *
   * <p>候选是夹具里的固定行，同一 IT 类里前面的用例会推进版本，因此每个写用例都先读一次再拼请求， 不假定 version 固定为 1。
   */
  private int currentCandidateVersion(String candidateId) throws Exception {
    var response =
        http.request(
            IsolatedHttp.JAVA,
            "/api/v1/question-candidates/" + candidateId + "/review-context",
            IsolatedHttp.CREATOR,
            "user");
    assertEquals(200, response.statusCode(), response.body());
    return mapper.readTree(response.body()).path("candidate").path("version").asInt();
  }

  private int candidateVersion(IsolatedPostgres db, String candidateId) throws Exception {
    return scalar(
        db, "SELECT version FROM question_candidates WHERE id = ?", UUID.fromString(candidateId));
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

  /** 该候选相关的审核审计条数。 */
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

  private int policyAuditsFor(IsolatedPostgres db, String entityType, String action)
      throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement(
                "SELECT count(*) FROM audit_events WHERE entity_type = ? AND action = ?")) {
      statement.setString(1, entityType);
      statement.setString(2, action);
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

  private static int scalar(IsolatedPostgres db, String sql, Object parameter) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement = connection.prepareStatement(sql)) {
      statement.setObject(1, parameter);
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }
}
