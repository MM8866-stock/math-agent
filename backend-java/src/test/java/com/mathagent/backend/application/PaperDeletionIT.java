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
 * S2-07 试卷删除的真实 HTTP 契约：批删的逐张独立提交与产物引用保护。
 *
 * <p>夹具 {@code stage2-delete-v1} 的三张试卷里，甲与丙可删，乙的产物被一道**共享题**引用（该题同时挂在乙与丙 上）。因此批删 [甲,乙,丙]
 * 必须给出「两张成功、一张失败」—— 既证明单张失败不回滚整批，也证明被保留题引用的 产物确实挡住了删除。
 */
class PaperDeletionIT {
  private static final String A = "20000000-0000-0000-0000-000000000401";
  private static final String B = "20000000-0000-0000-0000-000000000402";
  private static final String C = "20000000-0000-0000-0000-000000000403";
  private static final String SHARED_ARTIFACT = "70000000-0000-0000-0000-000000000402";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void batchDeleteCommitsPerPaperAndKeepsReferencedArtifacts() throws Exception {
    var db = new IsolatedPostgres();
    JsonNode body =
        send(
            "POST",
            "/api/v1/papers/batch-delete",
            "{\"paper_ids\":[\"" + A + "\",\"" + B + "\",\"" + C + "\"]}",
            IsolatedHttp.ADMIN,
            "admin",
            200);

    assertEquals(2, body.path("deleted_count").asInt());
    assertEquals(1, body.path("failed_count").asInt());
    assertEquals(3, body.path("results").size());
    // 逐项结果里每张一条，失败的那条带业务码而不是把整批变成 409。
    for (JsonNode item : body.path("results")) {
      if (B.equals(item.path("paper_id").asText())) {
        assertEquals("failed", item.path("status").asText());
        assertEquals("RESOURCE_IN_USE", item.path("code").asText());
      } else {
        assertEquals("deleted", item.path("status").asText());
      }
    }

    // 甲与丙已消失，乙与它的产物、引用都保留。
    assertEquals(0, rows(db, "papers", A));
    assertEquals(0, rows(db, "papers", C));
    assertEquals(1, rows(db, "papers", B));
    assertEquals(1, rows(db, "processing_artifacts", SHARED_ARTIFACT));
    assertTrue(references(db, SHARED_ARTIFACT) > 0);
  }

  @Test
  void batchDeleteRequiresAdmin() throws Exception {
    var db = new IsolatedPostgres();
    // 用乙而不是甲：批删用例会真的删掉甲与丙，乙则因产物被保留题引用而留下，
    // 因此只有它能在这两个用例任意顺序下都稳定存在。
    JsonNode body =
        send(
            "POST",
            "/api/v1/papers/batch-delete",
            "{\"paper_ids\":[\"" + B + "\"]}",
            IsolatedHttp.CREATOR,
            "user",
            403);
    assertEquals("PERMISSION_DENIED", body.path("error").path("code").asText());
    assertEquals("Administrator permission required", body.path("error").path("message").asText());
    assertEquals(1, rows(db, "papers", B));
  }

  @Test
  void historicalResultsRequiresAdmin() throws Exception {
    var db = new IsolatedPostgres();
    var request =
        HttpRequest.newBuilder(
                URI.create(
                    "http://127.0.0.1:"
                        + IsolatedHttp.JAVA
                        + "/api/v1/papers/"
                        + A
                        + "/historical-results"))
            .timeout(Duration.ofSeconds(20))
            .header("Authorization", "Bearer " + http.token(IsolatedHttp.CREATOR, "user"))
            .DELETE()
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(403, response.statusCode(), response.body());
    assertEquals(1, rows(db, "papers", B));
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

  private int rows(IsolatedPostgres db, String table, String id) throws Exception {
    try (var connection = db.connect();
        var statement =
            connection.prepareStatement("SELECT count(*) FROM " + table + " WHERE id = ?")) {
      statement.setObject(1, UUID.fromString(id));
      try (var result = statement.executeQuery()) {
        assertTrue(result.next());
        return result.getInt(1);
      }
    }
  }

  private int references(IsolatedPostgres db, String artifactId) throws Exception {
    try (var connection = db.connect();
        var statement =
            connection.prepareStatement(
                "SELECT count(*) FROM question_figure_references WHERE artifact_id = ?")) {
      statement.setObject(1, UUID.fromString(artifactId));
      try (var result = statement.executeQuery()) {
        assertTrue(result.next());
        return result.getInt(1);
      }
    }
  }
}
