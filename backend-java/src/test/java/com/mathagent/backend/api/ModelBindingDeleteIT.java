package com.mathagent.backend.api;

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
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;

/**
 * J3-1i 模型绑定删除的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>**必须与只读 IT 分两次调用**：本类会真的删掉一条草稿绑定。类内用 {@link Order} 固定顺序。
 *
 * <p>夹具里那条重建任务的 {@code old_binding_id} 指向生效版本 601，因此 601 属于「被未完成的切换 占用」——这是本条路由最容易被漏掉的拒绝分支。
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class ModelBindingDeleteIT {
  private static final String PATH = "/api/v1/settings/model-bindings";

  /** 生效版本，被重建任务当作旧版本引用。 */
  private static final String REFERENCED_BY_REBUILD = "5c000000-0000-0000-0000-000000000601";

  /** 题目定位的草稿，无重建历史，唯一可删的前态。 */
  private static final String DELETABLE = "5c000000-0000-0000-0000-000000000605";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  @Order(1)
  void guardsAreEnforced() throws Exception {
    JsonNode missing =
        delete("5c000000-0000-0000-0000-00000000dead", 1, IsolatedHttp.ADMIN, "admin", 404);
    assertEquals("Model binding not found", missing.path("error").path("message").asText());
    JsonNode stale = delete(DELETABLE, 99, IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("Model binding version conflict", stale.path("error").path("message").asText());
    assertEquals(1, stale.path("error").path("details").path("current_version").asInt());
    JsonNode denied = delete(DELETABLE, 1, IsolatedHttp.CREATOR, "user", 403);
    assertEquals("PERMISSION_DENIED", denied.path("error").path("code").asText());
  }

  @Test
  @Order(2)
  void bindingReferencedByActiveRebuildCannotBeDeleted() throws Exception {
    JsonNode body = delete(REFERENCED_BY_REBUILD, 3, IsolatedHttp.ADMIN, "admin", 409);
    // 与「状态不允许」共用 409，但码是 RESOURCE_IN_USE —— 前端据此提示先清理重建而不是改状态。
    assertEquals("RESOURCE_IN_USE", body.path("error").path("code").asText());
    assertEquals(
        "Model binding is referenced by an active embedding rebuild",
        body.path("error").path("message").asText());
    assertTrue(
        body.path("error").path("details").path("rebuild_id").asText().length() > 0,
        body.toString());
  }

  @Test
  @Order(3)
  void draftWithoutHistoryIsDeleted() throws Exception {
    var db = new IsolatedPostgres();
    assertEquals(1, bindingCount(db, DELETABLE), "删除前该绑定应当存在");
    delete(DELETABLE, 1, IsolatedHttp.ADMIN, "admin", 204);
    assertEquals(0, bindingCount(db, DELETABLE), "删除后该绑定不该还在");
    // 删除写入一条审计，证据里带删除计数。
    try (var connection = db.connect();
        var statement =
            connection.prepareStatement(
                "SELECT evidence->>'deleted_vectors' FROM audit_events WHERE entity_id = ?"
                    + " AND action = 'model_binding.deleted'")) {
      statement.setObject(1, UUID.fromString(DELETABLE));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next(), "应当写入一条 model_binding.deleted 审计");
        assertEquals("0", rows.getString(1));
      }
    }
    // 再删一次是 404，不是 409。
    JsonNode again = delete(DELETABLE, 1, IsolatedHttp.ADMIN, "admin", 404);
    assertEquals("RESOURCE_NOT_FOUND", again.path("error").path("code").asText());
  }

  /** 该绑定是否还在。 */
  private int bindingCount(IsolatedPostgres db, String bindingId) throws Exception {
    try (var connection = db.connect();
        var statement =
            connection.prepareStatement("SELECT count(*) FROM model_bindings WHERE id = ?")) {
      statement.setObject(1, UUID.fromString(bindingId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  /** 发一次真实 DELETE 到 Java 候选，断言状态码并返回响应体。 */
  private JsonNode delete(String bindingId, int version, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(
                URI.create(
                    "http://127.0.0.1:"
                        + IsolatedHttp.JAVA
                        + PATH
                        + "/"
                        + bindingId
                        + "?version="
                        + version))
            .timeout(Duration.ofSeconds(20))
            .header("Authorization", "Bearer " + http.token(userId, role))
            .DELETE()
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return response.body().isEmpty() ? mapper.createObjectNode() : mapper.readTree(response.body());
  }
}
