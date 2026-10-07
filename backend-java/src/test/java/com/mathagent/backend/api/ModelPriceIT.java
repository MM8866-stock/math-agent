package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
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
 * J3-2a 模型定价的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>**必须与只读 IT 分两次调用**：本类会改单价。类内用 {@link Order} 固定顺序。
 *
 * <p>要点是「两个价格同空同非空」与「改价不改写已计价的历史」：返填只补此前无价可算的行。 夹具里没有 {@code model_call_attempts} 行，因此返填条数恒为 0 ——
 * 返填逻辑本身未被本 IT 覆盖， 已在报告里登记。
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class ModelPriceIT {
  private static final String PATH = "/api/v1/settings/model-prices";

  /** 甲名下模型条目的**行 id**（改价入口按行 id 定位）。 */
  private static final String MODEL = "5b000000-0000-0000-0000-000000000001";

  /** 列表响应里的 models[].id 是**模型标识**而不是行 id —— 两者不能混用。 */
  private static final String MODEL_NAME = "gpt-fixture-4o";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  @Order(1)
  void guardsAreEnforced() throws Exception {
    JsonNode missing =
        put(
            "5b000000-0000-0000-0000-00000000dead",
            "{\"input_price\":\"1\"}",
            IsolatedHttp.ADMIN,
            "admin",
            404);
    assertEquals("Model price target not found", missing.path("error").path("message").asText());
    JsonNode denied = put(MODEL, "{\"input_price\":\"1\"}", IsolatedHttp.CREATOR, "user", 403);
    assertEquals("PERMISSION_DENIED", denied.path("error").path("code").asText());
  }

  @Test
  @Order(2)
  void unpairedPricesAreRejected() throws Exception {
    // 只给一个是矛盾的定价状态。
    JsonNode body = put(MODEL, "{\"input_price\":\"1.5\"}", IsolatedHttp.ADMIN, "admin", 400);
    assertEquals("VALIDATION_ERROR", body.path("error").path("code").asText());
    assertEquals(
        "Input and output prices must be set together",
        body.path("error").path("message").asText());
  }

  @Test
  @Order(3)
  void pricesAreAppliedEchoedAndCanBeCleared() throws Exception {
    JsonNode priced =
        put(
            MODEL,
            "{\"input_price\":\"1.5\",\"output_price\":\"123.456789\"}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertEquals(MODEL, priced.path("provider_model_id").asText());
    assertEquals("1.5000", priced.path("input_price").asText());
    assertEquals("123.456789", priced.path("output_price").asText());
    // 夹具里有两条未定价、一条已定价的历史调用：只补前两条，已计价的那条不动。
    assertEquals(2, priced.path("backfilled").asInt());
    var db = new IsolatedPostgres();
    // 费用向上取整到微元：(1000*1.5 + 500*123.456789) 元 → 63229 微元。
    assertEquals(63229, attemptCost(db, "5f000000-0000-0000-0000-000000000001"));
    // 输出为 0 的那条只按输入算：(2000*1.5) 元 → 3000 微元。
    assertEquals(3000, attemptCost(db, "5f000000-0000-0000-0000-000000000002"));
    // 已计价的行保持原值 —— 改价不改写已计价的历史。
    assertEquals(999, attemptCost(db, "5f000000-0000-0000-0000-000000000003"));
    assertTrue(priced.path("price_updated_at").asText().length() > 0, priced.toString());
    // 读回与写响应同形 —— 两侧共读同一份库。
    JsonNode list = http.both("/api/v1/settings/model-providers", IsolatedHttp.ADMIN, "admin", 200);
    JsonNode model = null;
    for (JsonNode provider : list) {
      for (JsonNode item : provider.path("models")) {
        if (MODEL_NAME.equals(item.path("id").asText())) model = item;
      }
    }
    assertTrue(model != null, "该模型条目应在列表里");
    assertEquals("1.5000", model.path("input_price").asText());

    // 两个都给 null 表示撤下定价。
    JsonNode cleared =
        put(
            MODEL,
            "{\"input_price\":null,\"output_price\":null}",
            IsolatedHttp.ADMIN,
            "admin",
            200);
    assertNull(cleared.path("input_price").asText(null));
    assertNull(cleared.path("output_price").asText(null));
  }

  /** 该历史调用的费用（微元）；未定价返回 -1。 */
  private int attemptCost(IsolatedPostgres db, String attemptId) throws Exception {
    try (var connection = db.connect();
        var statement =
            connection.prepareStatement(
                "SELECT cost_micros FROM model_call_attempts WHERE attempt_id = ?")) {
      statement.setObject(1, UUID.fromString(attemptId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        int value = rows.getInt(1);
        return rows.wasNull() ? -1 : value;
      }
    }
  }

  /** 发一次真实 PUT 到 Java 候选。 */
  private JsonNode put(String modelId, String json, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(
                URI.create("http://127.0.0.1:" + IsolatedHttp.JAVA + PATH + "/" + modelId))
            .timeout(Duration.ofSeconds(30))
            .header("Authorization", "Bearer " + http.token(userId, role))
            .header("Content-Type", "application/json")
            .PUT(HttpRequest.BodyPublishers.ofString(json))
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
  }
}
