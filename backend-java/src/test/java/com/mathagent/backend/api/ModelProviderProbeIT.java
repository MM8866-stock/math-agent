package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.support.IsolatedHttp;
import com.mathagent.backend.support.LocalHttpStub;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import org.junit.jupiter.api.Test;

/**
 * J3-1j 模型提供方试探测的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>本路由不写库，因此可与只读 IT 同轮。本类覆盖失败路径；模型出站已允许私网， 用本机替身返回 503 证明私网准入与上游响应失败是两个不同阶段。成功路径见 {@link
 * ModelProviderSuccessIT}。
 *
 * <p>所有替身只在专属隔离容器内监听，不读取日常配置，也不调用真实提供方。
 */
class ModelProviderProbeIT {
  private static final String PATH = "/api/v1/settings/model-providers/probe";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void privateAddressIsAllowedButUpstreamFailureIsReported() throws Exception {
    try (var stub = new LocalHttpStub()) {
      stub.respondJson(503, "{\"error\":\"unavailable\"}");
      JsonNode body =
          probe(stub.url("/v1"), "sk-fixture-00000001", "m", IsolatedHttp.ADMIN, "admin", 200);
      assertEquals("failed", body.path("status").asText());
      assertEquals("request_failed", body.path("failure_reason").asText());
      assertEquals(1024, body.path("expected_dimension").asInt());
      assertEquals(1, stub.count(), "私网请求必须到达替身，而不是被旧公网限制拒绝");
    }
  }

  @Test
  void invalidBodyAndNonAdminAreRejected() throws Exception {
    JsonNode invalid = probe("https://8.8.8.8/v1", "short", "m", IsolatedHttp.ADMIN, "admin", 422);
    assertTrue(invalid.path("detail").isArray(), invalid.toString());
    JsonNode denied =
        probe("https://8.8.8.8/v1", "sk-fixture-00000002", "m", IsolatedHttp.CREATOR, "user", 403);
    assertEquals("PERMISSION_DENIED", denied.path("error").path("code").asText());
  }

  @Test
  void unreachableUpstreamReportsFailedStatusNotAnError() throws Exception {
    // 解析不出来或连不上都是**探测失败**，按 200 + status=failed 返回，不是服务异常。
    JsonNode body =
        probe(
            "https://nonexistent.example.invalid/v1",
            "sk-fixture-00000003",
            "m",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals("failed", body.path("status").asText());
    assertEquals(1024, body.path("expected_dimension").asInt());
    assertTrue(body.path("failure_reason").asText().length() > 0, body.toString());
    assertTrue(body.path("latency_ms").asLong() >= 0, body.toString());
  }

  @Test
  void unreachableAddressReportsFailedStatus() throws Exception {
    // 公网字面量能过准入，但隔离环境连不出去，同样按探测失败返回。
    JsonNode body =
        probe("https://8.8.8.8/v1", "sk-fixture-00000004", "m", IsolatedHttp.ADMIN, "admin", 200);
    assertEquals("failed", body.path("status").asText());
    assertEquals(1024, body.path("expected_dimension").asInt());
  }

  /** 发一次真实探测请求到 Java 候选。 */
  private JsonNode probe(
      String apiUrl, String apiKey, String modelName, String userId, String role, int status)
      throws Exception {
    String json =
        "{\"api_url\":\""
            + apiUrl
            + "\",\"api_key\":\""
            + apiKey
            + "\",\"model_name\":\""
            + modelName
            + "\"}";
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
