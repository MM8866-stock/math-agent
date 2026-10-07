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

  /**
   * 驳回用例的专属候选。
   *
   * <p>它与 {@link #LEGACY} 分属不同试卷，避免两个会改状态的用例共用同一行 —— 共用时谁先跑谁赢， 断言就随执行顺序时红时绿（`QuestionDeletionIT` 与
   * `ZjwCandidateReviewIT` 修过同一类缺陷）。 它能通过审核者判定，靠的是夹具里论文 105 的 `current_result_job_id` 指向 job 105。
   */
  private static final String REJECTABLE = "4c000000-0000-0000-0000-000000000112";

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

  /**
   * 批准 legacy 候选。
   *
   * <p>夹具里该候选所属试卷的来源序号 1 已被一条 {@code candidate_id} 为 NULL 的历史关联占用， 因此按 Python 的 {@code
   * _paper_question} 判据（{@code relation.candidate_id != candidate.id}） 得到 409 {@code
   * DUPLICATE_PUBLISH}，且不得产生正式题。成功的发布路径需要一条来源序号空闲的候选， 留给 parity scope 的 {@code
   * B-candidate-approve-001} 覆盖。
   */
  @Test
  void approveIsRejectedWhenTheSourceOrderIsAlreadyLinked() throws Exception {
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
            409);
    assertEquals("DUPLICATE_PUBLISH", body.path("error").path("code").asText());
    // 失败不留正式题，也不改关联行数。
    assertEquals(questionsBefore, rows(db, "questions"));
    assertEquals(relationsBefore, rows(db, "paper_questions"));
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
            "/api/v1/question-candidates/" + REJECTABLE + "/reject",
            "{\"version\":"
                + currentCandidateVersion(REJECTABLE)
                + ",\"reason\":\"S2-04 契约样本：题干与来源不符\"}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals(REJECTABLE, body.path("id").asText());
    assertEquals("rejected", body.path("status").asText());
    assertEquals("rejected", candidateStatus(db, REJECTABLE));
    assertEquals(1, policyAuditsFor(db, "question_candidate", "review.rejected", REJECTABLE));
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

  /**
   * 该实体上某动作的审计条数。
   *
   * <p>必须按实体限定：审计表是全局的，而同一个隔离库里可能同时跑着别的审核用例； 只按 action 计数会让两个类互相踩（谁先驳回谁把对方的 1 变成 2）。
   */
  private int policyAuditsFor(
      IsolatedPostgres db, String entityType, String action, String entityId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement(
                "SELECT count(*) FROM audit_events WHERE entity_type = ? AND action = ?"
                    + " AND entity_id = ?")) {
      statement.setString(1, entityType);
      statement.setString(2, action);
      statement.setObject(3, UUID.fromString(entityId));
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
