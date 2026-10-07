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
import org.junit.jupiter.api.Test;

/**
 * S2-06 审核策略的真实 HTTP 契约：空策略前态下的惰性创建、版本化更新、恢复默认与权限判定。
 *
 * <p>写请求只打 Java 候选（18001）：两端共用同一库，若对同一行先后写入，第二端会读到已改状态而必然冲突。 读请求走 {@link IsolatedHttp#both}
 * 同时校验两端投影一致，并用只读连接独立读回策略行与审计。
 */
class ReviewPolicyIT {
  private static final String PATH = "/api/v1/settings/review-policy";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void getReturnsTheCurrentPolicyAndKeepsASingleCurrentRow() throws Exception {
    var db = new IsolatedPostgres();
    // 策略是全局单行：同一 IT 类里其它用例会推进版本，因此这里断言「与库中当前行一致」而不是固定的 v1。
    // 空库上的惰性创建由 parity scope 的 A-policy-get-001 覆盖（那里每个 case 都是全新前态）。
    JsonNode body = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(maxVersion(db), body.path("version").asInt());
    assertEquals(1, currentRows(db));
    double[] expected = currentRatios(db);
    assertEquals(expected[0], body.path("auto_approve_min_confidence").asDouble(), 1e-9);
    assertEquals(expected[1], body.path("provisional_min_confidence").asDouble(), 1e-9);
    assertEquals(expected[2], body.path("random_sample_rate").asDouble(), 1e-9);
    assertEquals(expected[3], body.path("similar_candidate_threshold").asDouble(), 1e-9);
    assertEquals(expected[4], body.path("auto_duplicate_threshold").asDouble(), 1e-9);
    assertEquals(currentEnabled(db), body.path("auto_approve_enabled").asBoolean());
  }

  @Test
  void nonAdminIsRejectedWithoutCreatingAnyRow() throws Exception {
    var db = new IsolatedPostgres();
    int before = policyRows(db);
    JsonNode body = send("GET", PATH, null, IsolatedHttp.CREATOR, "user", 403);
    assertEquals("PERMISSION_DENIED", body.path("error").path("code").asText());
    assertEquals("Administrator permission required", body.path("error").path("message").asText());
    assertEquals(0, policyRows(db));
    assertEquals(0, policyAudits(db, "review_policy.created"));
  }

  @Test
  void updateRetiresTheOldVersionAndInsertsANewOne() throws Exception {
    var db = new IsolatedPostgres();
    int current = currentVersion();
    int rowsBefore = policyRows(db);
    JsonNode body =
        send(
            "PUT",
            PATH,
            "{\"version\":"
                + current
                + ",\"auto_approve_enabled\":false,\"auto_approve_min_confidence\":0.9,"
                + "\"provisional_min_confidence\":0.7,\"random_sample_rate\":0.2,"
                + "\"similar_candidate_threshold\":0.9,\"auto_duplicate_threshold\":0.99}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals(current + 1, body.path("version").asInt());
    assertEquals(false, body.path("auto_approve_enabled").asBoolean());
    assertEquals(0.9, body.path("auto_approve_min_confidence").asDouble(), 1e-9);
    assertEquals(0.99, body.path("auto_duplicate_threshold").asDouble(), 1e-9);
    // 历史行保留、当前行唯一，并新增一条更新审计。
    assertEquals(rowsBefore + 1, policyRows(db));
    assertEquals(1, currentRows(db));
    assertEquals(1, policyAudits(db, "review_policy.updated"));
    // 写后状态两端投影一致。
    JsonNode readBack = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(current + 1, readBack.path("version").asInt());
    assertEquals(false, readBack.path("auto_approve_enabled").asBoolean());
  }

  @Test
  void staleVersionIsRejectedWithCurrentVersionInDetails() throws Exception {
    var db = new IsolatedPostgres();
    int current = currentVersion();
    int rowsBefore = policyRows(db);
    JsonNode body =
        send(
            "PUT",
            PATH,
            "{\"version\":"
                + (current + 98)
                + ",\"auto_approve_enabled\":true,\"auto_approve_min_confidence\":0.95,"
                + "\"provisional_min_confidence\":0.8,\"random_sample_rate\":0.1,"
                + "\"similar_candidate_threshold\":0.92,\"auto_duplicate_threshold\":0.98}",
            IsolatedHttp.ADMIN,
            "admin",
            409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals("Review policy version conflict", body.path("error").path("message").asText());
    assertEquals(current, body.path("error").path("details").path("current_version").asInt());
    // 失败不留新版本。
    assertEquals(rowsBefore, policyRows(db));
  }

  @Test
  void restoreDefaultsAppendsANewVersion() throws Exception {
    var db = new IsolatedPostgres();
    int current = currentVersion();
    int rowsBefore = policyRows(db);
    send(
        "PUT",
        PATH,
        "{\"version\":"
            + current
            + ",\"auto_approve_enabled\":false,\"auto_approve_min_confidence\":0.9,"
            + "\"provisional_min_confidence\":0.7,\"random_sample_rate\":0.2,"
            + "\"similar_candidate_threshold\":0.9,\"auto_duplicate_threshold\":0.99}",
        IsolatedHttp.ADMIN,
        "admin",
        200);
    JsonNode body =
        send(
            "POST",
            PATH + "/restore-defaults",
            "{\"version\":" + (current + 1) + "}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals(current + 2, body.path("version").asInt());
    assertEquals(true, body.path("auto_approve_enabled").asBoolean());
    assertEquals(0.95, body.path("auto_approve_min_confidence").asDouble(), 1e-9);
    assertEquals(0.98, body.path("auto_duplicate_threshold").asDouble(), 1e-9);
    // 恢复默认是新增版本，不删除历史、不把 version 重置为 1。
    assertEquals(rowsBefore + 2, policyRows(db));
    assertEquals(1, currentRows(db));
    assertEquals(1, policyAudits(db, "review_policy.defaults_restored"));
    assertEquals(current + 2, maxVersion(db));
  }

  @Test
  void thresholdOrderIsRejectedWithoutWriting() throws Exception {
    var db = new IsolatedPostgres();
    int current = currentVersion();
    int rowsBefore = policyRows(db);
    JsonNode body =
        send(
            "PUT",
            PATH,
            "{\"version\":"
                + current
                + ",\"auto_approve_enabled\":true,\"auto_approve_min_confidence\":0.8,"
                + "\"provisional_min_confidence\":0.8,\"random_sample_rate\":0.1,"
                + "\"similar_candidate_threshold\":0.92,\"auto_duplicate_threshold\":0.98}",
            IsolatedHttp.ADMIN,
            "admin",
            422);
    assertEquals("value_error", body.path("detail").get(0).path("type").asText());
    assertEquals("body", body.path("detail").get(0).path("loc").get(0).asText());
    assertEquals(rowsBefore, policyRows(db));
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

  private int policyRows(IsolatedPostgres db) throws Exception {
    return count(db, "SELECT count(*) FROM review_policies");
  }

  private int currentRows(IsolatedPostgres db) throws Exception {
    return count(db, "SELECT count(*) FROM review_policies WHERE is_current");
  }

  private int maxVersion(IsolatedPostgres db) throws Exception {
    return count(db, "SELECT coalesce(max(version), 0) FROM review_policies");
  }

  /**
   * 以管理员身份 GET 一次并返回当前版本。
   *
   * <p>空策略库时这个调用会惰性创建 v1，因此比直接读 max(version) 安全：后者在空库上返回 0， 用它拼出的 PUT 会因为 version >= 1 被拒。
   */
  private int currentVersion() throws Exception {
    JsonNode body = send("GET", PATH, null, IsolatedHttp.ADMIN, "admin", 200);
    return body.path("version").asInt();
  }

  /** 当前行的 auto_approve_enabled。 */
  private boolean currentEnabled(IsolatedPostgres db) throws Exception {
    try (var connection = db.connect();
        var statement = connection.createStatement();
        var rows =
            statement.executeQuery(
                "SELECT auto_approve_enabled FROM review_policies WHERE is_current")) {
      assertTrue(rows.next());
      return rows.getBoolean(1);
    }
  }

  /** 当前行的五个比例，顺序与 Python ReviewPolicyValues 一致。 */
  private double[] currentRatios(IsolatedPostgres db) throws Exception {
    try (var connection = db.connect();
        var statement = connection.createStatement();
        var rows =
            statement.executeQuery(
                "SELECT auto_approve_min_confidence, provisional_min_confidence, random_sample_rate,"
                    + " similar_candidate_threshold, auto_duplicate_threshold FROM review_policies"
                    + " WHERE is_current")) {
      assertTrue(rows.next());
      double[] values = new double[5];
      for (int index = 0; index < values.length; index++) values[index] = rows.getDouble(index + 1);
      return values;
    }
  }

  private int policyAudits(IsolatedPostgres db, String action) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement(
                "SELECT count(*) FROM audit_events WHERE entity_type = 'review_policy'"
                    + " AND action = ?")) {
      statement.setString(1, action);
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  private static int count(IsolatedPostgres db, String sql) throws Exception {
    try (var connection = db.connect();
        var statement = connection.createStatement();
        var rows = statement.executeQuery(sql)) {
      assertTrue(rows.next());
      return rows.getInt(1);
    }
  }
}
