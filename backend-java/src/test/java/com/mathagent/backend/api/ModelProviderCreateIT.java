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
 * J3-1f 模型提供方新建的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>**必须与只读 IT 分两次调用**：本类会真的新增提供方，而只读类断言精确的列表长度。
 *
 * <p>成功路径用**公网 IP 字面量**（{@code https://8.8.8.8/v1}）：出站准入对字面量短路， 不触发
 * DNS，因此在无外网的隔离环境里也能确定地跑完整条落库链路。用域名就只能验到 「解析不出来被拒」，覆盖不到写路径。
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class ModelProviderCreateIT {
  private static final String PATH = "/api/v1/settings/model-providers";

  /** 夹具里已存在的显示名，用于唯一性冲突。 */
  private static final String EXISTING_NAME = "对齐样本-甲";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  @Order(1)
  void privateAddressIsAcceptedAfterTheRestrictionWasRemoved() throws Exception {
    // 2026-10-06 按用户指示移除公网地址限制：自建模型服务就在私网/回环上，
    // 保存内网地址必须能成功落库。原先这里断言的是 400 VALIDATION_ERROR。
    var db = new IsolatedPostgres();
    int before = providerCount(db);
    JsonNode body =
        send(
            "{\"name\":\"新样本-内网\",\"api_url\":\"https://10.0.0.1/v1\","
                + "\"api_key\":\"sk-fixture-00000001\",\"model_name\":\"embed-x\"}",
            IsolatedHttp.ADMIN,
            "admin",
            201);
    assertEquals("新样本-内网", body.path("name").asText(), body.toString());
    assertEquals("https://10.0.0.1/v1", body.path("api_url").asText(), body.toString());
    assertEquals(before + 1, providerCount(db), "内网地址现在应当真的写库");
  }

  @Test
  @Order(2)
  void invalidBodyIs422WithFieldDetail() throws Exception {
    // 缺 name、api_key 太短。
    JsonNode body =
        send(
            "{\"api_url\":\"https://8.8.8.8/v1\",\"api_key\":\"short\"}",
            IsolatedHttp.ADMIN,
            "admin",
            422);
    JsonNode detail = body.path("detail");
    assertTrue(detail.isArray() && detail.size() >= 2, body.toString());
    assertEquals("body", detail.get(0).path("loc").get(0).asText());
    // 没有任何模型也没有 model_name。
    JsonNode missingModel =
        send(
            "{\"name\":\"新样本-空模型\",\"api_url\":\"https://8.8.8.8/v1\","
                + "\"api_key\":\"sk-fixture-00000002\"}",
            IsolatedHttp.ADMIN,
            "admin",
            422);
    assertTrue(missingModel.path("detail").isArray(), missingModel.toString());
    // 非管理员被挡在管理员入口外。
    JsonNode denied =
        send(
            "{\"name\":\"新样本-越权\",\"api_url\":\"https://8.8.8.8/v1\","
                + "\"api_key\":\"sk-fixture-00000003\",\"model_name\":\"embed-x\"}",
            IsolatedHttp.CREATOR,
            "user",
            403);
    assertEquals("PERMISSION_DENIED", denied.path("error").path("code").asText());
  }

  @Test
  @Order(3)
  void duplicateNameIsRejected() throws Exception {
    JsonNode body =
        send(
            "{\"name\":\""
                + EXISTING_NAME
                + "\",\"api_url\":\"https://8.8.8.8/v1\","
                + "\"api_key\":\"sk-fixture-00000004\",\"model_name\":\"embed-x\"}",
            IsolatedHttp.ADMIN,
            "admin",
            409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals(
        "Model provider name or model id already exists",
        body.path("error").path("message").asText());
  }

  @Test
  @Order(4)
  void publicLiteralIsCreatedAndReadBackConsistently() throws Exception {
    var db = new IsolatedPostgres();
    int before = providerCount(db);
    JsonNode created =
        send(
            "{\"name\":\"新样本-公网\",\"provider_type\":\"openai\","
                + "\"api_url\":\"https://8.8.8.8/v1\",\"api_key\":\"sk-fixture-abcdef01\","
                + "\"headers\":{\"X-Tenant\":\"fixture-new\"},"
                + "\"models\":[{\"id\":\"gpt-new\",\"display_name\":\"新模型\","
                + "\"supports_chat\":true}]}",
            IsolatedHttp.ADMIN,
            "admin",
            201);
    assertEquals("新样本-公网", created.path("name").asText());
    assertEquals(1, created.path("version").asInt());
    assertTrue(created.path("enabled").asBoolean());
    assertEquals("****ef01", created.path("key_mask").asText());
    assertTrue(created.path("has_api_key").asBoolean());
    // 请求头只回名称与掩码，明文不回传。
    assertEquals("X-Tenant", created.path("header_names").get(0).asText());
    assertEquals("****", created.path("header_masks").path("X-Tenant").asText());
    assertFalse(created.toString().contains("fixture-new"), "请求头明文不该出现在响应里");
    assertFalse(created.toString().contains("sk-fixture-abcdef01"), "密钥明文不该出现在响应里");
    assertEquals(1, created.path("models").size());
    // 单价不在创建契约里（改价走专用接口），新建的模型未定价。
    assertTrue(created.path("models").get(0).path("input_price").isNull());
    assertEquals(before + 1, providerCount(db));

    // 读回必须与创建响应一致 —— 两侧共读同一份库。
    JsonNode list = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    JsonNode found = null;
    for (JsonNode provider : list) {
      if ("新样本-公网".equals(provider.path("name").asText())) found = provider;
    }
    assertTrue(found != null, "新建的提供方应出现在列表里");
    assertEquals(created, found, "创建响应与列表读回不一致");
  }

  /** 提供方总行数。 */
  private int providerCount(IsolatedPostgres db) throws Exception {
    try (var connection = db.connect();
        var statement = connection.createStatement();
        var rows = statement.executeQuery("SELECT count(*) FROM model_providers")) {
      assertTrue(rows.next());
      return rows.getInt(1);
    }
  }

  /** 发一次真实 POST 到 Java 候选，断言状态码并返回响应体。 */
  private JsonNode send(String json, String userId, String role, int status) throws Exception {
    var request =
        HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + IsolatedHttp.JAVA + PATH))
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
