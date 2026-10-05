package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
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
 * J3-1n 模型提供方更新的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>**必须与只读 IT 分两次调用**：本类会改配置。类内用 {@link Order} 固定顺序， 且版本一律从库里现读 —— 写死版本会变成顺序依赖（连接测试那一片踩过）。
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class ModelProviderUpdateIT {
  private static final String PATH = "/api/v1/settings/model-providers";

  /** 甲：启用中、有密钥、有请求头。 */
  private static final String PROVIDER = "5a000000-0000-0000-0000-000000000001";

  /** 乙的显示名，用于唯一性冲突。 */
  private static final String TAKEN_NAME = "对齐样本-乙";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  @Order(1)
  void guardsAreEnforced() throws Exception {
    JsonNode missing =
        patch(
            "5a000000-0000-0000-0000-00000000dead",
            "{\"version\":1}",
            IsolatedHttp.ADMIN,
            "admin",
            404);
    assertEquals("Model provider not found", missing.path("error").path("message").asText());
    JsonNode invalid = patch(PROVIDER, "{\"name\":\"x\"}", IsolatedHttp.ADMIN, "admin", 422);
    assertTrue(invalid.path("detail").isArray(), invalid.toString());
    JsonNode denied =
        patch(PROVIDER, "{\"version\":1,\"name\":\"x\"}", IsolatedHttp.CREATOR, "user", 403);
    assertEquals("PERMISSION_DENIED", denied.path("error").path("code").asText());
  }

  @Test
  @Order(2)
  void staleVersionAndDuplicateNameAreRejected() throws Exception {
    var db = new IsolatedPostgres();
    int version = providerVersion(db, PROVIDER);
    JsonNode stale =
        patch(PROVIDER, "{\"version\":99,\"name\":\"新名\"}", IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("Model provider version conflict", stale.path("error").path("message").asText());
    assertEquals(version, stale.path("error").path("details").path("current_version").asInt());
    JsonNode duplicate =
        patch(
            PROVIDER,
            "{\"version\":" + version + ",\"name\":\"" + TAKEN_NAME + "\"}",
            IsolatedHttp.ADMIN,
            "admin",
            409);
    assertEquals("VERSION_CONFLICT", duplicate.path("error").path("code").asText());
  }

  @Test
  @Order(3)
  void nameStyleAndHeaderClearingAreApplied() throws Exception {
    var db = new IsolatedPostgres();
    int before = providerVersion(db, PROVIDER);
    // 先改一次名字与风格。
    JsonNode renamed =
        patch(
            PROVIDER,
            "{\"version\":" + before + ",\"name\":\"更新后的甲\",\"api_style\":\"responses\"}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals("更新后的甲", renamed.path("name").asText());
    assertEquals("responses", renamed.path("api_style").asText());
    assertEquals(before + 1, renamed.path("version").asInt());
    // 请求头未被触碰时保持原样。
    assertEquals(2, renamed.path("header_names").size());

    // clear_headers 优先于 headers：清空后不回传任何名字。
    JsonNode cleared =
        patch(
            PROVIDER,
            "{\"version\":" + (before + 1) + ",\"clear_headers\":true}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals(0, cleared.path("header_names").size());
    assertEquals(0, cleared.path("header_masks").size());
    assertEquals(before + 2, cleared.path("version").asInt());
    assertFalse(cleared.toString().contains("fixture-token-a"), "清空后不该还有旧请求头");

    // 读回与写响应同形 —— 两侧共读同一份库。
    JsonNode list = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    JsonNode found = null;
    for (JsonNode provider : list) {
      if (PROVIDER.equals(provider.path("id").asText())) found = provider;
    }
    assertTrue(found != null, "该提供方应仍在列表里");
    assertEquals(cleared, found, "更新响应与列表读回不一致");
  }

  /** 该提供方当前的版本。 */
  private int providerVersion(IsolatedPostgres db, String providerId) throws Exception {
    try (var connection = db.connect();
        var statement =
            connection.prepareStatement("SELECT version FROM model_providers WHERE id = ?")) {
      statement.setObject(1, UUID.fromString(providerId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  /** 发一次真实 PATCH 到 Java 候选。 */
  private JsonNode patch(String providerId, String json, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(
                URI.create("http://127.0.0.1:" + IsolatedHttp.JAVA + PATH + "/" + providerId))
            .timeout(Duration.ofSeconds(60))
            .header("Authorization", "Bearer " + http.token(userId, role))
            .header("Content-Type", "application/json")
            .method("PATCH", HttpRequest.BodyPublishers.ofString(json))
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
  }
}
