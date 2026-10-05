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
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;

/**
 * J3-1d 模型提供方删除的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>**必须与只读的 {@code ModelProviderIT}/{@code ModelBindingIT} 分两次调用**：本类会真的删掉一个
 * 提供方，而那两个类断言精确的列表长度与版本数。夹具在两次调用之间会被探测出不一致并重建。
 *
 * <p>类内用 {@link Order} 固定顺序，让唯一的删除用例最后跑 —— JUnit 默认顺序虽然确定，但不保证 符合这里的依赖。
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class ModelProviderDeleteIT {
  private static final String PATH = "/api/v1/settings/model-providers";

  /** 甲：启用中，删除应被「必须先停用」挡住。 */
  private static final String ENABLED = "5a000000-0000-0000-0000-000000000001";

  /** 乙：已停用，但仍有一条绑定引用。 */
  private static final String WITH_BINDINGS = "5a000000-0000-0000-0000-000000000002";

  /** 丙：已停用且无绑定，唯一可删的前态。 */
  private static final String DELETABLE = "5a000000-0000-0000-0000-000000000003";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  @Order(1)
  void enabledProviderCannotBeDeleted() throws Exception {
    JsonNode body = delete(ENABLED, 3, IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals(
        "Model provider must be disabled before deletion",
        body.path("error").path("message").asText());
  }

  @Test
  @Order(2)
  void providerWithBindingsCannotBeDeleted() throws Exception {
    JsonNode body = delete(WITH_BINDINGS, 1, IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals(
        "Model provider still has model bindings", body.path("error").path("message").asText());
    // 停用与「仍有绑定」共用同一个错误码，靠 details 区分 —— 前端据此提示先解绑。
    assertEquals(
        "question_extract_text",
        body.path("error").path("details").path("affected_purposes").get(0).asText());
  }

  @Test
  @Order(3)
  void staleVersionAndUnknownProviderAreRejected() throws Exception {
    JsonNode stale = delete(ENABLED, 99, IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("Model provider version conflict", stale.path("error").path("message").asText());
    assertEquals(3, stale.path("error").path("details").path("current_version").asInt());
    JsonNode missing =
        delete("5a000000-0000-0000-0000-00000000dead", 1, IsolatedHttp.ADMIN, "admin", 404);
    assertEquals("RESOURCE_NOT_FOUND", missing.path("error").path("code").asText());
    assertEquals("Model provider not found", missing.path("error").path("message").asText());
    // 非管理员同样被挡在管理员入口外。
    JsonNode denied = delete(DELETABLE, 2, IsolatedHttp.CREATOR, "user", 403);
    assertEquals("PERMISSION_DENIED", denied.path("error").path("code").asText());
  }

  @Test
  @Order(4)
  void disabledProviderWithoutBindingsIsDeleted() throws Exception {
    delete(DELETABLE, 2, IsolatedHttp.ADMIN, "admin", 204);
    // 删除后两侧都必须看不到它 —— 读回走 both()，Python 与 Java 共读同一份库。
    JsonNode body = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(2, body.size(), body.toString());
    for (JsonNode provider : body) {
      assertTrue(!DELETABLE.equals(provider.path("id").asText()), "已删除的提供方仍在列表里");
    }
    // 再删一次是 404，不是 409。
    JsonNode again = delete(DELETABLE, 2, IsolatedHttp.ADMIN, "admin", 404);
    assertEquals("RESOURCE_NOT_FOUND", again.path("error").path("code").asText());
  }

  /** 发一次真实 DELETE 到 Java 候选，断言状态码并返回响应体。 */
  private JsonNode delete(String providerId, int version, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(
                URI.create(
                    "http://127.0.0.1:"
                        + IsolatedHttp.JAVA
                        + PATH
                        + "/"
                        + providerId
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
