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
 * S2-03 试卷编辑的真实 HTTP 契约：行锁 + 乐观锁 version、差量审计与 no-op 语义。
 *
 * <p>写请求只打 Java 候选（18001）：两端共用同一库，若对同一行先后写入，第二端会读到已改状态而必然冲突。写后状态再用 Python 参考 （18003）与 Java
 * 各读一次做投影对比，并用只读连接独立读回版本与审计。
 */
class PaperEditIT {
  private static final String P1 = "20000000-0000-0000-0000-000000000101";
  private static final String P2 = "20000000-0000-0000-0000-000000000102";
  private static final String P3 = "20000000-0000-0000-0000-000000000103";
  private static final String ABSENT = "20000000-0000-0000-0000-000000000099";
  private static final String ORIGINAL_P1_TITLE = "S2-01 契约试卷甲";
  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void patchUpdatesTitleBumpsVersionAndWritesAudit() throws Exception {
    var db = new IsolatedPostgres();
    int auditsBefore = paperAudits(db, P1);
    JsonNode body =
        patch(
            P1,
            "{\"version\":1,\"paper_title\":\"S2-03 改名后的试卷\"}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals(P1, body.path("id").asText());
    assertEquals("S2-03 改名后的试卷", body.path("paper_title").asText());
    assertEquals(2, body.path("version").asInt());
    // 未提交的字段保持原值。
    assertEquals(2025, body.path("exam_year").asInt());
    assertEquals("北京", body.path("region").asText());
    // 写后状态两端投影一致。
    JsonNode readBack = http.both("/api/v1/papers/" + P1, IsolatedHttp.CREATOR, "user", 200);
    assertEquals("S2-03 改名后的试卷", readBack.path("paper_title").asText());
    assertEquals(2, readBack.path("version").asInt());
    // 独立读回：版本与审计各一条，向量表未被触碰。
    assertEquals(2, version(db, P1));
    assertEquals(auditsBefore + 1, paperAudits(db, P1));
    assertEquals(
        canonical(
            "{\"paper_title\": {\"new\": \"S2-03 改名后的试卷\", \"old\": \""
                + ORIGINAL_P1_TITLE
                + "\"}}"),
        canonicalAuditChanges(db, P1));
    assertEquals(0, embeddingRows(db));
  }

  @Test
  void patchWithExplicitNullClearsNullableField() throws Exception {
    var db = new IsolatedPostgres();
    JsonNode body =
        patch(P2, "{\"version\":1,\"exam_year\":null}", IsolatedHttp.CREATOR, "user", 200);
    assertEquals(P2, body.path("id").asText());
    assertTrue(body.path("exam_year").isNull());
    assertEquals(2, body.path("version").asInt());
    assertEquals("S2-01 契约试卷乙", body.path("paper_title").asText());
    assertEquals(2, version(db, P2));
    assertEquals(
        canonical("{\"exam_year\": {\"new\": null, \"old\": 2025}}"),
        canonicalAuditChanges(db, P2));
  }

  @Test
  void patchNoOpKeepsVersionAndWritesNullChanges() throws Exception {
    var db = new IsolatedPostgres();
    JsonNode body = patch(P3, "{\"version\":1,\"region\":null}", IsolatedHttp.CREATOR, "user", 200);
    assertEquals(P3, body.path("id").asText());
    assertTrue(body.path("region").isNull());
    // SQLAlchemy 只在脏字段存在时才发 UPDATE，因此 no-op 不递增版本。
    assertEquals(1, body.path("version").asInt());
    assertEquals(1, version(db, P3));
    assertEquals(1, paperAudits(db, P3));
    assertEquals("null", canonicalAuditChanges(db, P3));
  }

  @Test
  void staleVersionIsRejectedWithoutSideEffects() throws Exception {
    var db = new IsolatedPostgres();
    int before = version(db, P3);
    int auditsBefore = paperAudits(db, P3);
    JsonNode body =
        patch(P3, "{\"version\":99,\"paper_title\":\"过期版本写入\"}", IsolatedHttp.CREATOR, "user", 409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals("Paper version conflict", body.path("error").path("message").asText());
    // 正文与版本都不变，也没有新增审计。
    assertEquals(before, version(db, P3));
    assertEquals(auditsBefore, paperAudits(db, P3));
    assertEquals(
        "S2-01 契约试卷丙",
        http.both("/api/v1/papers/" + P3, IsolatedHttp.CREATOR, "user", 200)
            .path("paper_title")
            .asText());
  }

  @Test
  void missingPaperIs404() throws Exception {
    JsonNode body =
        patch(ABSENT, "{\"version\":1,\"paper_title\":\"不存在\"}", IsolatedHttp.CREATOR, "user", 404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
    assertEquals("Paper not found", body.path("error").path("message").asText());
  }

  /** 只对 Java 候选发 PATCH，返回其响应体；写路径不能两端共用同一行。 */
  private JsonNode patch(String paperId, String json, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(
                URI.create("http://127.0.0.1:" + IsolatedHttp.JAVA + "/api/v1/papers/" + paperId))
            .timeout(Duration.ofSeconds(20))
            .header("Content-Type", "application/json")
            .header("Authorization", "Bearer " + http.token(userId, role))
            .method("PATCH", HttpRequest.BodyPublishers.ofString(json))
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
  }

  private int version(IsolatedPostgres db, String paperId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement("SELECT version FROM papers WHERE id = ?")) {
      statement.setObject(1, UUID.fromString(paperId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  private int paperAudits(IsolatedPostgres db, String paperId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement(
                "SELECT count(*) FROM audit_events WHERE action = 'paper.updated' AND paper_id = ?")) {
      statement.setObject(1, UUID.fromString(paperId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  /** 审计 changes 的规范化文本；无变化时为 SQL NULL。 */
  /** 去掉空白后的规范化文本：Postgres jsonb 文本无空格，期望值可能带空格。 */
  private static String canonical(String value) {
    return value.replace(" ", "");
  }

  private String canonicalAuditChanges(IsolatedPostgres db, String paperId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement(
                "SELECT changes FROM audit_events WHERE action = 'paper.updated' AND paper_id = ?"
                    + " ORDER BY created_at DESC, id DESC LIMIT 1")) {
      statement.setObject(1, UUID.fromString(paperId));
      try (var rows = statement.executeQuery()) {
        if (!rows.next()) return "missing";
        String raw = rows.getString(1);
        return raw == null ? "null" : raw.replace(" ", "");
      }
    }
  }

  private int embeddingRows(IsolatedPostgres db) throws Exception {
    try (var connection = db.connect();
        var statement = connection.createStatement();
        var rows = statement.executeQuery("SELECT count(*) FROM question_embeddings")) {
      assertTrue(rows.next());
      return rows.getInt(1);
    }
  }
}
