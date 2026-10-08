package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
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
import org.junit.jupiter.api.MethodOrderer.OrderAnnotation;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;

/**
 * 保留对话绑定**启用链路**的隔离契约，夹具 {@code stage3-model-success-v1}。
 *
 * <p>这条路由（{@code POST /settings/model-bindings/{id}/activate}）此前在 Java 控制器里没有入口。 本类验证按 Python
 * {@code activate_chat_binding} 迁移的对话分支：版本校验、状态必须 ready、 原子退休同用途旧 active、置为新 active 并写生效时刻与审计。
 *
 * <p>夹具刻意造出「同用途 601 active / 602 ready」，让「退休旧的、启用新的」这条最容易被漏掉的 原子切换被真实走到；603 是 draft，用来验证「不是 ready
 * 不许启用」；604 是向量用途，用来验证 **向量分支未迁移时不假装成功**（回 501，而不是复用对话补全的成功形状）。
 *
 * <p>**必须与只读 IT 分两次调用**：本类会改绑定状态。类内用 {@link Order} 固定顺序。
 */
@TestMethodOrder(OrderAnnotation.class)
class ModelBindingActivationIT {
  private static final String PATH = "/api/v1/settings/model-bindings";

  /** 题目定位：旧 active（v1）。启用 v2 后应被退休。 */
  private static final String OLD_ACTIVE = "5c100000-0000-0000-0000-000000000601";

  /** 题目定位：ready（v2）。可被启用。 */
  private static final String READY = "5c100000-0000-0000-0000-000000000602";

  /** 切题：draft（v1）。不是 ready，不许启用。 */
  private static final String DRAFT = "5c100000-0000-0000-0000-000000000603";

  /** 题目向量：draft。向量分支未迁移。 */
  private static final String EMBEDDING = "5c100000-0000-0000-0000-000000000604";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  @Order(1)
  void guardsAreEnforced() throws Exception {
    JsonNode missing =
        activate("5c100000-0000-0000-0000-00000000dead", 1, IsolatedHttp.ADMIN, "admin", 404);
    assertEquals("Model binding not found", missing.path("error").path("message").asText());
    // 版本不符：带出当前版本。
    JsonNode stale = activate(READY, 99, IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("VERSION_CONFLICT", stale.path("error").path("code").asText());
    assertEquals(2, stale.path("error").path("details").path("current_version").asInt());
    // 非管理员：403。
    JsonNode denied = activate(READY, 2, IsolatedHttp.CREATOR, "user", 403);
    assertEquals("PERMISSION_DENIED", denied.path("error").path("code").asText());
  }

  @Test
  @Order(2)
  void nonReadyBindingCannotBeActivated() throws Exception {
    JsonNode body = activate(DRAFT, 1, IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals("Model binding is not ready", body.path("error").path("message").asText());
    assertEquals("draft", body.path("error").path("details").path("current_status").asText());
  }

  /**
   * 向量用途未迁移：回 501，绝不假装成功。
   *
   * <p>若这里返回 200/202 且 {@code activated=true}，前端会以为向量已切好，而实际一条向量都没重建。
   */
  @Test
  @Order(3)
  void embeddingActivationIsExplicitlyNotImplemented() throws Exception {
    JsonNode body = activate(EMBEDDING, 1, IsolatedHttp.ADMIN, "admin", 501);
    assertEquals("NOT_IMPLEMENTED", body.path("error").path("code").asText());
  }

  /** 成功启用：退休同用途旧 active、新版本变 active 并写生效时刻，返回体形状与 Python 一致。 */
  @Test
  @Order(4)
  void readyBindingActivatesAndRetiresThePreviousActive() throws Exception {
    JsonNode body = activate(READY, 2, IsolatedHttp.ADMIN, "admin", 202);
    assertEquals(READY, body.path("binding_id").asText());
    assertTrue(body.path("activated").asBoolean(), body.toString());
    assertNull(body.path("rebuild").isNull() ? null : body.path("rebuild"), "对话分支没有重建任务");

    var db = new IsolatedPostgres();
    assertEquals("active", status(db, READY), "新版本应生效");
    assertEquals("retired", status(db, OLD_ACTIVE), "同用途旧 active 应被退休");
    assertTrue(effectiveAt(db, READY) != null, "启用应写生效时刻");
    // 逐字段对齐 Python activate_chat_binding：退休**不写 retired_at**（只有 purpose_controls 那条路径才写）。
    assertTrue(retiredAt(db, OLD_ACTIVE) == null, "退休旧版本不应写 retired_at");
    // 审计：动作与 retired_binding_id 都要落库。
    try (var connection = db.connect();
        var statement =
            connection.prepareStatement(
                "SELECT evidence->>'status', evidence->>'retired_binding_id'"
                    + " FROM audit_events WHERE entity_id = ? AND action = 'model_binding.activated'")) {
      statement.setObject(1, UUID.fromString(READY));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next(), "应当写入一条 model_binding.activated 审计");
        assertEquals("active", rows.getString(1));
        assertEquals(OLD_ACTIVE, rows.getString(2));
      }
    }
  }

  /** 读回：列表里题目定位的 active 已换成新版本。 */
  @Test
  @Order(5)
  void listReflectsTheNewActiveVersion() throws Exception {
    JsonNode list = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    JsonNode layout = null;
    for (JsonNode purpose : list) {
      if ("question_layout".equals(purpose.path("purpose").asText())) layout = purpose;
    }
    assertTrue(layout != null, "应当有 question_layout 用途");
    assertEquals(READY, layout.path("active").path("id").asText());
    assertEquals(2, layout.path("active").path("config_version").asInt());
  }

  /** 该绑定的当前状态。 */
  private String status(IsolatedPostgres db, String bindingId) throws Exception {
    try (var connection = db.connect();
        var statement =
            connection.prepareStatement("SELECT status::text FROM model_bindings WHERE id = ?")) {
      statement.setObject(1, UUID.fromString(bindingId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getString(1);
      }
    }
  }

  /** 该绑定的生效时刻；未生效返回 null。 */
  private Object effectiveAt(IsolatedPostgres db, String bindingId) throws Exception {
    try (var connection = db.connect();
        var statement =
            connection.prepareStatement("SELECT effective_at FROM model_bindings WHERE id = ?")) {
      statement.setObject(1, UUID.fromString(bindingId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getObject(1);
      }
    }
  }

  /** 该绑定的退休时刻；从未写过 retired_at 时返回 null。 */
  private Object retiredAt(IsolatedPostgres db, String bindingId) throws Exception {
    try (var connection = db.connect();
        var statement =
            connection.prepareStatement("SELECT retired_at FROM model_bindings WHERE id = ?")) {
      statement.setObject(1, UUID.fromString(bindingId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getObject(1);
      }
    }
  }

  /** 发一次真实 POST activate 到 Java 候选。 */
  private JsonNode activate(String bindingId, int version, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(
                URI.create(
                    "http://127.0.0.1:" + IsolatedHttp.JAVA + PATH + "/" + bindingId + "/activate"))
            .timeout(Duration.ofSeconds(30))
            .header("Authorization", "Bearer " + http.token(userId, role))
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString("{\"version\":" + version + "}"))
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
  }
}
