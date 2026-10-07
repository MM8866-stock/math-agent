package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.support.IsolatedHttp;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import org.junit.jupiter.api.Test;

/**
 * J3-1m 保存前模型发现的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>本路由不写库，因此可与只读 IT 同轮。
 *
 * <p>可验的是**复用已保存配置的判据** —— 尤其是「换了地址就不复用密钥」这条：密钥只发往它原本
 * 绑定的地址，换地址又没给新密钥时必须明确拒绝，而不是把旧密钥发到新地址去。出站本身在隔离环境 必然失败（无外网），因此成功路径未覆盖。
 */
class ModelProviderDiscoveryIT {
  private static final String PATH = "/api/v1/settings/model-providers/discover-models";

  /** 甲：已保存，api_base_url 为 https://api-a.example.invalid/v1。 */
  private static final String PROVIDER = "5a000000-0000-0000-0000-000000000001";

  private static final String STORED_URL = "https://api-a.example.invalid/v1";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void changedEndpointWithoutKeyIsRejectedRatherThanReusingTheOldKey() throws Exception {
    // 换地址又没给新密钥：明确拒绝，绝不把旧密钥发到新地址去。
    JsonNode body =
        send(
            "{\"provider_id\":\""
                + PROVIDER
                + "\",\"api_url\":\"https://api-other.example.invalid/v1\"}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals("failed", body.path("status").asText());
    assertEquals("api_key_required_for_changed_endpoint", body.path("failure_reason").asText());
    assertEquals(0, body.path("models").size());
  }

  @Test
  void sameEndpointReusesTheStoredKeyAndProceedsToTheNetwork() throws Exception {
    // 地址一致时复用已保存的密钥，于是会真的发起出站请求 —— 隔离环境无外网，因此失败。
    // 判据是「没有停在 api_key_required_for_changed_endpoint」。
    JsonNode body =
        send(
            "{\"provider_id\":\"" + PROVIDER + "\",\"api_url\":\"" + STORED_URL + "\"}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals("failed", body.path("status").asText());
    assertTrue(
        !"api_key_required_for_changed_endpoint".equals(body.path("failure_reason").asText()),
        "地址一致时应当复用密钥并继续出站，而不是要求新密钥: " + body);
  }

  @Test
  void withoutProviderIdTheGivenKeyIsUsed() throws Exception {
    JsonNode body =
        send(
            "{\"api_url\":\"https://api-c.example.invalid/v1\",\"api_key\":\"sk-fixture-00000009\"}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals("failed", body.path("status").asText());
    assertTrue(body.path("failure_reason").asText().length() > 0, body.toString());
  }

  @Test
  void guardsAreEnforced() throws Exception {
    JsonNode missing =
        send(
            "{\"provider_id\":\"5a000000-0000-0000-0000-00000000dead\",\"api_url\":\"https://x.example.invalid\"}",
            IsolatedHttp.ADMIN,
            "admin",
            404);
    assertEquals("Model provider not found", missing.path("error").path("message").asText());
    JsonNode invalid =
        send("{\"api_key\":\"sk-fixture-00000010\"}", IsolatedHttp.ADMIN, "admin", 422);
    assertTrue(invalid.path("detail").isArray(), invalid.toString());
    JsonNode denied =
        send("{\"api_url\":\"https://x.example.invalid\"}", IsolatedHttp.CREATOR, "user", 403);
    assertEquals("PERMISSION_DENIED", denied.path("error").path("code").asText());
  }

  /** 发一次真实发现请求到 Java 候选。 */
  private JsonNode send(String json, String userId, String role, int status) throws Exception {
    var request =
        HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + IsolatedHttp.JAVA + PATH))
            .timeout(Duration.ofSeconds(60))
            .header("Authorization", "Bearer " + http.token(userId, role))
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(json))
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
  }
}
