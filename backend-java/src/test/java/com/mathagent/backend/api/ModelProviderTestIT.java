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
import org.junit.jupiter.api.Test;

/**
 * J3-1l 连接测试的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>**必须与只读 IT 分两次调用**：本类会回写 connection_status 并递增版本。
 *
 * <p>出站请求在隔离环境必然失败（无外网），但**探测目标的选择逻辑照样可验** —— 响应的 {@code probe_kind}
 * 直接反映按两级优先级选中了哪条绑定。这正是本路由最容易被做错的 部分，而且它不依赖上游可达。
 */
class ModelProviderTestIT {
  private static final String PATH = "/api/v1/settings/model-providers";

  /** 甲：有 active 的题目向量绑定（601），应选 embedding。 */
  private static final String WITH_EMBEDDING = "5a000000-0000-0000-0000-000000000001";

  /**
   * 丁：没有绑定，应退到 models 通用发现而不是假定向量模型。
   *
   * <p>夹具里只有甲与丁有可用密钥；乙、丙的密钥密文为空，而 Python 在探测**之前**先解密， 解不开就抛 —— 两侧都是 500，因此不作为探测目标选择的样本。
   */
  private static final String WITHOUT_BINDINGS = "5a000000-0000-0000-0000-000000000004";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void probeKindFollowsTheTwoLevelBindingPriority() throws Exception {
    // 有 active 的题目向量绑定时优先验它：向量对结构与维度要求更严，先验更有信息量。
    JsonNode embedding = test(WITH_EMBEDDING, 3, IsolatedHttp.ADMIN, "admin", 200);
    assertEquals("embedding", embedding.path("probe_kind").asText());
    assertEquals("question_embedding", embedding.path("purpose").asText());
    assertEquals("embed-fixture-v3", embedding.path("model_name").asText());

    // 完全没有绑定时退到通用发现，不假定任何模型。
    JsonNode models = test(WITHOUT_BINDINGS, 1, IsolatedHttp.ADMIN, "admin", 200);
    assertEquals("models", models.path("probe_kind").asText());
    assertTrue(models.path("purpose").isNull(), models.toString());
    assertTrue(models.path("model_name").isNull(), models.toString());
  }

  @Test
  void unreachableUpstreamIsRecordedAsFailedWithBumpedVersion() throws Exception {
    // 隔离环境无外网，探测必然失败；但结果要如实写库、版本要递增。
    // 版本从库里现读：本类其它用例也会改同一个提供方，写死版本会变成顺序依赖。
    var db = new IsolatedPostgres();
    int before = providerVersion(db, WITHOUT_BINDINGS);
    JsonNode body = test(WITHOUT_BINDINGS, before, IsolatedHttp.ADMIN, "admin", 200);
    assertEquals("failed", body.path("status").asText());
    assertTrue(body.path("failure_reason").asText().length() > 0, body.toString());
    assertEquals(before + 1, body.path("version").asInt(), "连接测试应递增版本");
    assertTrue(body.path("latency_ms").asLong() >= 0, body.toString());
    // 写回结果在列表读回里可见 —— 两侧共读同一份库。
    JsonNode list = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    JsonNode found = null;
    for (JsonNode provider : list) {
      if (WITHOUT_BINDINGS.equals(provider.path("id").asText())) found = provider;
    }
    assertTrue(found != null, "该提供方应仍在列表里");
    assertEquals("failed", found.path("connection_status").asText());
    assertEquals(before + 1, found.path("version").asInt());
  }

  @Test
  void guardsAreEnforced() throws Exception {
    JsonNode missing =
        test("5a000000-0000-0000-0000-00000000dead", 1, IsolatedHttp.ADMIN, "admin", 404);
    assertEquals("Model provider not found", missing.path("error").path("message").asText());
    JsonNode denied =
        test(
            WITHOUT_BINDINGS,
            providerVersion(new IsolatedPostgres(), WITHOUT_BINDINGS),
            IsolatedHttp.CREATOR,
            "user",
            403);
    assertEquals("PERMISSION_DENIED", denied.path("error").path("code").asText());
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

  /** 发一次真实连接测试到 Java 候选。 */
  private JsonNode test(String providerId, int version, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(
                URI.create(
                    "http://127.0.0.1:" + IsolatedHttp.JAVA + PATH + "/" + providerId + "/test"))
            .timeout(Duration.ofSeconds(60))
            .header("Authorization", "Bearer " + http.token(userId, role))
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString("{\"version\":" + version + "}"))
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
  }
}
