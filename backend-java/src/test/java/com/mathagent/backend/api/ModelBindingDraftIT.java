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
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;

/**
 * J3-1h 模型绑定草稿创建的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>**必须与只读 IT 分两次调用**：本类会新增草稿绑定，而只读类断言精确的版本数。
 *
 * <p>要点是「草稿按期用途独立编号」：新草稿的 config_version 是该用途现有最大值 + 1， 与其它用途互不影响。IT 用两个不同用途各建一条来验证这一点。
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class ModelBindingDraftIT {
  private static final String BASE = "/api/v1/settings/model-bindings";
  private static final String SPLIT_DRAFTS = BASE + "/question-split/drafts";

  /** 甲：启用中，配有 gpt-fixture-4o（支持对话）。 */
  private static final String ENABLED_PROVIDER = "5a000000-0000-0000-0000-000000000001";

  /** 乙：已停用。 */
  private static final String DISABLED_PROVIDER = "5a000000-0000-0000-0000-000000000002";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  @Order(1)
  void unsupportedPurposeIs404() throws Exception {
    JsonNode body =
        send(
            BASE + "/question_embedding/drafts",
            draft(ENABLED_PROVIDER, "gpt-fixture-4o"),
            IsolatedHttp.ADMIN,
            "admin",
            404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
    assertEquals(
        "Model binding purpose is not supported", body.path("error").path("message").asText());
  }

  @Test
  @Order(2)
  void providerAndModelGuardsAreEnforced() throws Exception {
    // 停用的提供方不能建草稿。
    JsonNode disabled =
        send(
            SPLIT_DRAFTS,
            draft(DISABLED_PROVIDER, "fixture-legacy"),
            IsolatedHttp.ADMIN,
            "admin",
            409);
    assertEquals(
        "Model provider must be enabled before creating a binding draft",
        disabled.path("error").path("message").asText());
    // 未配置的模型。
    JsonNode unknownModel =
        send(
            SPLIT_DRAFTS,
            draft(ENABLED_PROVIDER, "no-such-model"),
            IsolatedHttp.ADMIN,
            "admin",
            400);
    assertEquals("VALIDATION_ERROR", unknownModel.path("error").path("code").asText());
    assertEquals(
        "Model must be configured on the selected provider",
        unknownModel.path("error").path("message").asText());
    // 不存在的提供方。
    JsonNode unknownProvider =
        send(
            SPLIT_DRAFTS,
            draft("5a000000-0000-0000-0000-00000000dead", "gpt-fixture-4o"),
            IsolatedHttp.ADMIN,
            "admin",
            404);
    assertEquals(
        "Model provider not found", unknownProvider.path("error").path("message").asText());
    // 缺 provider_id 是 422。
    JsonNode invalid =
        send(SPLIT_DRAFTS, "{\"model_name\":\"gpt-fixture-4o\"}", IsolatedHttp.ADMIN, "admin", 422);
    assertTrue(invalid.path("detail").isArray(), invalid.toString());
    // 非管理员。
    JsonNode denied =
        send(
            SPLIT_DRAFTS,
            draft(ENABLED_PROVIDER, "gpt-fixture-4o"),
            IsolatedHttp.CREATOR,
            "user",
            403);
    assertEquals("PERMISSION_DENIED", denied.path("error").path("code").asText());
    JsonNode businessParameters = mapper.readTree(draft(ENABLED_PROVIDER, "gpt-fixture-4o"));
    ((com.fasterxml.jackson.databind.node.ObjectNode) businessParameters)
        .set("parameters", mapper.readTree("{\"max_output_tokens\":4096}"));
    JsonNode rejected =
        send(SPLIT_DRAFTS, businessParameters.toString(), IsolatedHttp.ADMIN, "admin", 422);
    assertTrue(rejected.toString().contains("/api/v1/settings/process-policies"));
  }

  @Test
  @Order(3)
  void draftIsNumberedPerPurpose() throws Exception {
    var db = new IsolatedPostgres();
    int before = maxVersion(db, "question_split");
    JsonNode created =
        send(
            SPLIT_DRAFTS,
            draft(ENABLED_PROVIDER, "gpt-fixture-4o"),
            IsolatedHttp.ADMIN,
            "admin",
            201);
    assertEquals("question_split", created.path("purpose").asText());
    assertEquals("draft", created.path("status").asText());
    assertTrue(created.path("enabled").asBoolean());
    assertEquals(before + 1, created.path("config_version").asInt());
    assertEquals("gpt-fixture-4o", created.path("model_name").asText());
    // 历史兼容响应仍补默认值；数据库中不能因选模型保存业务预算或能力上限。
    JsonNode parameters = created.path("parameters");
    assertEquals("json_object", parameters.path("response_format").asText());
    assertEquals("/chat/completions", parameters.path("api_path").asText());
    assertFalse(parameters.has("context_window"), "模型能力快照不该出现在响应参数里");
    assertEquals(before + 1, maxVersion(db, "question_split"));
    assertIdentityOnlyParameters(db, created.path("id").asText());

    // 另一个用途独立编号：不受切题那条影响。
    int layoutBefore = maxVersion(db, "question_layout");
    JsonNode layout =
        send(
            BASE + "/question_layout/drafts",
            draft(ENABLED_PROVIDER, "gpt-fixture-mini"),
            IsolatedHttp.ADMIN,
            "admin",
            201);
    assertEquals("question_layout", layout.path("purpose").asText());
    assertEquals(layoutBefore + 1, layout.path("config_version").asInt());
    assertEquals(before + 1, maxVersion(db, "question_split"), "别的用途建草稿不该改动切题的版本");
    assertEquals(200000, layout.path("parameters").path("max_input_chars").asInt());
    assertIdentityOnlyParameters(db, layout.path("id").asText());
  }

  private void assertIdentityOnlyParameters(IsolatedPostgres db, String bindingId)
      throws Exception {
    try (var connection = db.connect();
        var statement =
            connection.prepareStatement(
                "SELECT parameters::text FROM model_bindings WHERE id = ?")) {
      statement.setObject(1, java.util.UUID.fromString(bindingId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        assertEquals(
            mapper.readTree("{\"api_path\":\"/chat/completions\"}"),
            mapper.readTree(rows.getString(1)));
      }
    }
  }

  /** 该用途现有的最大 config_version。 */
  private int maxVersion(IsolatedPostgres db, String purpose) throws Exception {
    try (var connection = db.connect();
        var statement =
            connection.prepareStatement(
                "SELECT coalesce(max(config_version), 0) FROM model_bindings WHERE purpose = ?")) {
      statement.setString(1, purpose);
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  /** 最小草稿请求体。 */
  private static String draft(String providerId, String modelName) {
    return "{\"provider_id\":\"" + providerId + "\",\"model_name\":\"" + modelName + "\"}";
  }

  /** 发一次真实 POST 到 Java 候选，断言状态码并返回响应体。 */
  private JsonNode send(String path, String json, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + IsolatedHttp.JAVA + path))
            .timeout(Duration.ofSeconds(20))
            .header("Authorization", "Bearer " + http.token(userId, role))
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(json))
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
  }
}
