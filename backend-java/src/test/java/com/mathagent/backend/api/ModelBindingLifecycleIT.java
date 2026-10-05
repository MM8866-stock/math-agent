package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.support.IsolatedHttp;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;

/**
 * J3-1g 模型绑定启停的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>**必须与只读 IT 分两次调用**：本类会改绑定的启停开关。类内用 {@link Order} 固定顺序。
 *
 * <p>要点是「停用只改开关」：不改 status、不递增版本、向量与历史全部保留，因此停用再恢复 应当回到原样。这与删除、与退休都不同。
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class ModelBindingLifecycleIT {
  private static final String PATH = "/api/v1/settings/model-bindings";

  /** 题目向量的生效版本（config_version=3）。 */
  private static final String ACTIVE = "5c000000-0000-0000-0000-000000000601";

  /** 草稿版本：不是生效版本，停用应被拒。 */
  private static final String DRAFT = "5c000000-0000-0000-0000-000000000603";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  @Order(1)
  void onlyActiveBindingCanBePaused() throws Exception {
    JsonNode body = post(DRAFT, "deactivate", 5, IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals(
        "Only the active model binding can be paused or resumed",
        body.path("error").path("message").asText());
    assertEquals("draft", body.path("error").path("details").path("current_status").asText());
  }

  @Test
  @Order(2)
  void staleVersionUnknownBindingAndNonAdminAreRejected() throws Exception {
    JsonNode stale = post(ACTIVE, "deactivate", 99, IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("Model binding version conflict", stale.path("error").path("message").asText());
    assertEquals(3, stale.path("error").path("details").path("current_version").asInt());
    JsonNode missing =
        post(
            "5c000000-0000-0000-0000-00000000dead",
            "deactivate",
            1,
            IsolatedHttp.ADMIN,
            "admin",
            404);
    assertEquals("Model binding not found", missing.path("error").path("message").asText());
    JsonNode denied = post(ACTIVE, "deactivate", 3, IsolatedHttp.CREATOR, "user", 403);
    assertEquals("PERMISSION_DENIED", denied.path("error").path("code").asText());
  }

  @Test
  @Order(3)
  void pausingKeepsStatusAndVersionAndCanBeResumed() throws Exception {
    JsonNode paused = post(ACTIVE, "deactivate", 3, IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(ACTIVE, paused.path("id").asText());
    assertFalse(paused.path("enabled").asBoolean());
    // 停用只改开关：状态仍是 active，版本仍是 3 —— 所以配置仍是该用途的生效版本。
    assertEquals("active", paused.path("status").asText());
    assertEquals(3, paused.path("config_version").asInt());

    JsonNode resumed = post(ACTIVE, "reactivate", 3, IsolatedHttp.ADMIN, "admin", 200);
    assertTrue(resumed.path("enabled").asBoolean());
    assertEquals("active", resumed.path("status").asText());
    assertEquals(3, resumed.path("config_version").asInt());

    // 读回与写响应同形 —— 参数经响应层校验补默认值，两侧共读同一份库。
    JsonNode list = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(resumed, list.get(0).path("active"), "恢复后的读回与写响应不一致");
  }

  /** 发一次真实 POST 到 Java 候选，断言状态码并返回响应体。 */
  private JsonNode post(
      String bindingId, String action, int version, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(
                URI.create(
                    "http://127.0.0.1:"
                        + IsolatedHttp.JAVA
                        + PATH
                        + "/"
                        + bindingId
                        + "/"
                        + action))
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
