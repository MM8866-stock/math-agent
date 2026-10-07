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
 * J3-1e 模型提供方停用的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>**必须与只读 IT 分两次调用**：本类会真的改状态。类内用 {@link Order} 固定顺序，让唯一的成功 用例最后跑。
 *
 * <p>重点在两条容易做错的语义：受保护状态（active/ready/testing/rebuilding/switching）在用就拒绝， 草稿不算；以及停用**不要求能解密**密钥 ——
 * 解不开也要允许停用并保留原密文。
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class ModelProviderDisableIT {
  private static final String PATH = "/api/v1/settings/model-providers";

  /** 甲：启用中，但被 active/ready 的绑定引用。 */
  private static final String PROTECTED = "5a000000-0000-0000-0000-000000000001";

  /** 丙：已停用且无绑定，停用是幂等的空操作。 */
  private static final String ALREADY_DISABLED = "5a000000-0000-0000-0000-000000000003";

  /** 丁：启用中且无绑定，唯一能真正停用的前态。 */
  private static final String DISABLEABLE = "5a000000-0000-0000-0000-000000000004";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  @Order(1)
  void providerUsedByProtectedBindingsCannotBeDisabled() throws Exception {
    JsonNode body = disable(PROTECTED, 3, IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals(
        "Model provider is used by protected bindings",
        body.path("error").path("message").asText());
    // 草稿状态的绑定不算「在用」，所以这里只出现被 active/ready 占用的两个用途。
    JsonNode purposes = body.path("error").path("details").path("affected_purposes");
    assertEquals(2, purposes.size(), purposes.toString());
    assertEquals("question_embedding", purposes.get(0).asText());
    assertEquals("question_split", purposes.get(1).asText());
  }

  @Test
  @Order(2)
  void staleVersionUnknownProviderAndNonAdminAreRejected() throws Exception {
    JsonNode stale = disable(DISABLEABLE, 99, IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("Model provider version conflict", stale.path("error").path("message").asText());
    assertEquals(1, stale.path("error").path("details").path("current_version").asInt());
    JsonNode missing =
        disable("5a000000-0000-0000-0000-00000000dead", 1, IsolatedHttp.ADMIN, "admin", 404);
    assertEquals("Model provider not found", missing.path("error").path("message").asText());
    JsonNode denied = disable(DISABLEABLE, 1, IsolatedHttp.CREATOR, "user", 403);
    assertEquals("PERMISSION_DENIED", denied.path("error").path("code").asText());
  }

  @Test
  @Order(3)
  void alreadyDisabledProviderIsUnchanged() throws Exception {
    JsonNode body = disable(ALREADY_DISABLED, 2, IsolatedHttp.ADMIN, "admin", 200);
    // 已是停用态且无需轮换时不写 revision、不递增版本 —— 停用是幂等的。
    assertFalse(body.path("enabled").asBoolean());
    assertEquals(2, body.path("version").asInt());
    assertEquals(0, revisionCount(ALREADY_DISABLED), "幂等停用不该新增 revision");
  }

  @Test
  @Order(4)
  void enabledProviderWithoutBindingsIsDisabled() throws Exception {
    int before = revisionCount(DISABLEABLE);
    JsonNode body = disable(DISABLEABLE, 1, IsolatedHttp.ADMIN, "admin", 200);
    assertFalse(body.path("enabled").asBoolean());
    assertEquals(2, body.path("version").asInt(), "停用应递增版本");
    assertEquals(before + 1, revisionCount(DISABLEABLE), "停用应写一条 revision 快照");
    // 响应与列表读回必须一致 —— 两侧共读同一份库。
    JsonNode list = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(4, list.size());
    JsonNode found = null;
    for (JsonNode provider : list) {
      if (DISABLEABLE.equals(provider.path("id").asText())) found = provider;
    }
    assertTrue(found != null, "停用后的提供方仍在列表里");
    assertEquals(body, found, "停用响应与列表读回不一致");
  }

  /** 该提供方的 revision 行数；用只读账号查，IT 不依赖应用的写路径。 */
  private int revisionCount(String providerId) throws Exception {
    try (var connection = new IsolatedPostgres().connect();
        var statement =
            connection.prepareStatement(
                "SELECT count(*) FROM model_provider_revisions WHERE provider_id = ?")) {
      statement.setObject(1, UUID.fromString(providerId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  /** 发一次真实 POST 到 Java 候选，断言状态码并返回响应体。 */
  private JsonNode disable(String providerId, int version, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(
                URI.create(
                    "http://127.0.0.1:" + IsolatedHttp.JAVA + PATH + "/" + providerId + "/disable"))
            .timeout(Duration.ofSeconds(20))
            .header("Authorization", "Bearer " + http.token(userId, role))
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString("{\"version\":" + version + "}"))
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
  }
}
