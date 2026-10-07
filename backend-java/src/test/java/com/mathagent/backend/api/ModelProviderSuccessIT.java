package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.support.IsolatedHttp;
import com.mathagent.backend.support.IsolatedPostgres;
import com.mathagent.backend.support.LocalHttpStub;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.UUID;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestInstance.Lifecycle;
import org.junit.jupiter.api.TestMethodOrder;

/**
 * 模型出站**成功链路**的隔离契约，夹具 {@code stage3-model-success-v1}。
 *
 * <p>本类用本机 {@link LocalHttpStub} 替身（绑定 127.0.0.1 临时端口）替代真实外部提供方： 隔离 runtime 里应用进程与 IT
 * 同处一个网络命名空间，替身对应用可见，因此能取得确定性的成功证据， 不依赖日常宿主服务或外网，也不产生真实计费。
 *
 * <p><b>替身地址在请求里 PATCH 进库，不写死在夹具里</b>：临时端口只有运行时才知道，夹具里那条 {@code http://127.0.0.1:1/v1}
 * 只是占位，测试开始前必须换成替身地址。
 *
 * <p>六条出站路由里本条覆盖四条成功路径：{@code probe}、{@code discover-models}、 {@code GET {id}/models}、{@code POST
 * {id}/test}，外加 PATCH 换钥探测的成功与「失败不覆盖」两条。
 *
 * <p>**必须与只读/删除类 IT 分两次调用**：本类会改提供方地址与密钥、递增版本。类内用 {@link Order} 固定顺序， 版本一律从库里现读 —— 写死版本会变成顺序依赖。
 */
@TestInstance(Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class ModelProviderSuccessIT {
  private static final String PATH = "/api/v1/settings/model-providers";

  /** 甲：启用中、有密钥、没有绑定 —— 探测口径退到通用 /models。 */
  private static final String PROVIDER_A = "5a100000-0000-0000-0000-000000000001";

  /** 乙：启用中、有密钥、有一条 active 的裁剪绑定 —— 探测口径是对话 /chat/completions。 */
  private static final String PROVIDER_B = "5a100000-0000-0000-0000-000000000002";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();
  private final LocalHttpStub stub = newStub();

  private static LocalHttpStub newStub() {
    try {
      return new LocalHttpStub();
    } catch (java.io.IOException error) {
      throw new IllegalStateException("local stub could not bind", error);
    }
  }

  /** 用例全部结束后释放替身端口。 */
  @org.junit.jupiter.api.AfterAll
  void closeStub() {
    stub.close();
  }

  /** 保存前试探测：地址可达且返回 1024 维向量即成功。 */
  @Test
  @Order(1)
  void probeSucceedsAgainstALocalStub() throws Exception {
    stub.reset();
    stub.respondJson(200, embeddingBody("stub-embed-model", 1024));
    JsonNode body =
        post(
            PATH + "/probe",
            "{\"api_url\":\""
                + stub.url("/v1")
                + "\",\"api_key\":\"sk-probe-key-0001\",\"model_name\":\"probe-model\"}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals("success", body.path("status").asText(), body.toString());
    assertEquals(1024, body.path("response_dimension").asInt());
    assertEquals("stub-embed-model", body.path("response_model").asText());
    assertTrue(body.path("failure_reason").isNull(), body.toString());
    // 真实打到替身上：一次 POST /v1/embeddings，带 Bearer 密钥。地址里的 /v1 必须保留。
    assertEquals(1, stub.count(), "应当恰好发一次探测");
    assertEquals("POST", stub.last().method());
    assertEquals("/v1/embeddings", stub.last().path());
    assertEquals("Bearer sk-probe-key-0001", stub.last().header("authorization"));
  }

  /** 保存前发现模型：接受 {@code {data: [...]}} 并按上游顺序去重。 */
  @Test
  @Order(2)
  void discoverModelsSucceedsAgainstALocalStub() throws Exception {
    stub.reset();
    stub.respondJson(
        200,
        "{\"data\":[{\"id\":\"discovered-a\",\"owned_by\":\"stub\"},{\"id\":\"discovered-b\"}]}");
    JsonNode body =
        post(
            PATH + "/discover-models",
            "{\"api_url\":\""
                + stub.url("/v1")
                + "\",\"api_key\":\"sk-discover-key-0001\",\"api_style\":\"chat_completions\"}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals("success", body.path("status").asText(), body.toString());
    JsonNode models = body.path("models");
    assertEquals(2, models.size(), body.toString());
    assertEquals("discovered-a", models.get(0).path("id").asText());
    assertEquals("stub", models.get(0).path("owned_by").asText());
    assertEquals("discovered-b", models.get(1).path("id").asText());
    assertEquals(1, stub.count());
    assertEquals("/v1/models", stub.last().path());
    assertEquals("Bearer sk-discover-key-0001", stub.last().header("authorization"));
  }

  /** 用已保存密钥拉取上游清单：密钥不出后端，替身应收到库里那把密钥。 */
  @Test
  @Order(3)
  void listModelsWithStoredKeySucceeds() throws Exception {
    var db = new IsolatedPostgres();
    int version = providerVersion(db, PROVIDER_A);
    // 先把地址指到替身（临时端口只有运行时才知道），带上真实基础路径 /v1。
    patch(
        PROVIDER_A,
        "{\"version\":" + version + ",\"api_url\":\"" + stub.url("/v1") + "\"}",
        IsolatedHttp.ADMIN,
        "admin",
        200);
    stub.reset();
    stub.respondJson(200, "{\"data\":[{\"id\":\"stored-a\"}]}");
    JsonNode body = get(PATH + "/" + PROVIDER_A + "/models", IsolatedHttp.ADMIN, "admin", 200);
    assertEquals("success", body.path("status").asText(), body.toString());
    assertEquals("stored-a", body.path("models").get(0).path("id").asText());
    assertEquals(1, stub.count());
    assertEquals("/v1/models", stub.last().path());
    assertEquals("Bearer sk-success-provider-a-0001", stub.last().header("authorization"));
  }

  /** 连接测试成功：甲无绑定 → 通用发现口径；结果如实写库并递增版本。 */
  @Test
  @Order(4)
  void connectionTestSucceedsForModelsProbe() throws Exception {
    var db = new IsolatedPostgres();
    int version = providerVersion(db, PROVIDER_A);
    stub.reset();
    stub.respondJson(200, "{\"data\":[{\"id\":\"any\"}]}");
    JsonNode body =
        post(
            PATH + "/" + PROVIDER_A + "/test",
            "{\"version\":" + version + "}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals("success", body.path("status").asText(), body.toString());
    assertEquals("models", body.path("probe_kind").asText());
    assertTrue(body.path("purpose").isNull(), body.toString());
    assertEquals(version + 1, body.path("version").asInt(), "连接测试应递增版本");
    assertEquals(1, stub.count());
    assertEquals("/v1/models", stub.last().path());
    // 写回结果在列表读回里可见 —— 两侧共读同一份库。
    JsonNode list = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    JsonNode found = find(list, PROVIDER_A);
    assertEquals("success", found.path("connection_status").asText());
    assertEquals(version + 1, found.path("version").asInt());
  }

  /** 连接测试成功：乙有 active 的裁剪绑定 → 对话口径，打到 /v1/chat/completions。 */
  @Test
  @Order(5)
  void connectionTestSucceedsForChatProbe() throws Exception {
    var db = new IsolatedPostgres();
    int version = providerVersion(db, PROVIDER_B);
    patch(
        PROVIDER_B,
        "{\"version\":" + version + ",\"api_url\":\"" + stub.url("/v1") + "\"}",
        IsolatedHttp.ADMIN,
        "admin",
        200);
    int afterPatch = providerVersion(db, PROVIDER_B);
    stub.reset();
    stub.respondJson(200, "{\"choices\":[{\"message\":{\"content\":\"{\\\"ok\\\":true}\"}}]}");
    JsonNode body =
        post(
            PATH + "/" + PROVIDER_B + "/test",
            "{\"version\":" + afterPatch + "}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals("success", body.path("status").asText(), body.toString());
    assertEquals("chat", body.path("probe_kind").asText());
    assertEquals("question_layout", body.path("purpose").asText());
    assertEquals("gpt-success-chat", body.path("model_name").asText());
    assertEquals(1, stub.count());
    assertEquals("POST", stub.last().method());
    assertEquals("/v1/chat/completions", stub.last().path());
    assertEquals("Bearer sk-success-provider-b-0002", stub.last().header("authorization"));
  }

  /** PATCH 换钥成功：先用新密钥探测，成功才落库并换成新掩码。 */
  @Test
  @Order(6)
  void keyRotationSucceedsWhenProbePasses() throws Exception {
    var db = new IsolatedPostgres();
    int version = providerVersion(db, PROVIDER_A);
    stub.reset();
    stub.respondJson(200, "{\"data\":[{\"id\":\"any\"}]}");
    JsonNode body =
        patch(
            PROVIDER_A,
            "{\"version\":"
                + version
                + ",\"replace_api_key\":true,\"confirm_replace_api_key\":true,"
                + "\"api_key\":\"sk-rotated-key-0002\"}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals(version + 1, body.path("version").asInt(), "换钥应递增版本");
    assertEquals("****0002", body.path("key_mask").asText(), body.toString());
    // 探测用的是**新**密钥，不是旧的。
    assertEquals("Bearer sk-rotated-key-0002", stub.last().header("authorization"));
    // 读回确认新密钥已生效。
    JsonNode list = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    assertEquals("****0002", find(list, PROVIDER_A).path("key_mask").asText());
  }

  /** PATCH 换钥失败：只记录失败事实，**不覆盖**有效配置（旧密钥、旧名字都保留）。 */
  @Test
  @Order(7)
  void failedKeyRotationDoesNotOverwriteConfiguration() throws Exception {
    var db = new IsolatedPostgres();
    int version = providerVersion(db, PROVIDER_A);
    stub.reset();
    // 上游拒绝新密钥。
    stub.respondJson(401, "{\"error\":\"unauthorized\"}");
    JsonNode body =
        patch(
            PROVIDER_A,
            "{\"version\":"
                + version
                + ",\"name\":\"改名不应生效\",\"replace_api_key\":true,"
                + "\"confirm_replace_api_key\":true,\"api_key\":\"sk-rejected-key-9999\"}",
            IsolatedHttp.ADMIN,
            "admin",
            422);
    assertEquals(
        "failed", body.path("error").path("details").path("status").asText(), body.toString());
    // 版本照样递增、连接状态写成失败，但配置字段一个都没动。
    assertEquals(version + 1, body.path("error").path("details").path("version").asInt());
    JsonNode list = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    JsonNode found = find(list, PROVIDER_A);
    assertEquals("成功链路样本-甲", found.path("name").asText(), "名字不该被改动");
    assertEquals("****0002", found.path("key_mask").asText(), "旧密钥不该被覆盖");
    assertEquals("failed", found.path("connection_status").asText());
  }

  /** 从列表里取出指定提供方；不存在则断言失败。 */
  private static JsonNode find(JsonNode list, String providerId) {
    for (JsonNode provider : list) {
      if (providerId.equals(provider.path("id").asText())) return provider;
    }
    throw new AssertionError("provider " + providerId + " not found in list");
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

  /** 造一个含 {@code count} 个浮点的向量响应体，供向量探测判定维度。 */
  private static String embeddingBody(String model, int count) {
    StringBuilder vector = new StringBuilder("[");
    for (int index = 0; index < count; index++) {
      if (index > 0) vector.append(',');
      vector.append("0.0");
    }
    vector.append(']');
    return "{\"data\":[{\"model\":\"" + model + "\",\"embedding\":" + vector + "}]}";
  }

  /** 发一次真实 POST 到 Java 候选。 */
  private JsonNode post(String path, String json, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + IsolatedHttp.JAVA + path))
            .timeout(Duration.ofSeconds(60))
            .header("Authorization", "Bearer " + http.token(userId, role))
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(json))
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
  }

  /** 发一次真实 GET 到 Java 候选。 */
  private JsonNode get(String path, String userId, String role, int status) throws Exception {
    var request =
        HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + IsolatedHttp.JAVA + path))
            .timeout(Duration.ofSeconds(60))
            .header("Authorization", "Bearer " + http.token(userId, role))
            .GET()
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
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
