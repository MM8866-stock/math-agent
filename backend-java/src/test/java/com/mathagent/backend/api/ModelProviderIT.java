package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.mathagent.backend.support.IsolatedHttp;
import org.junit.jupiter.api.Test;

/**
 * J3-1 模型提供方列表的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>每个用例都走 {@link IsolatedHttp#both}，因此 Python 参考（18003）与 Java 候选（18001）必须给出同一响应。 这正是本切片要证明的事：Java
 * 的 Fernet 解密与 Python 一致，连请求头名称与掩码都逐字段对得上。
 *
 * <p>夹具的请求头密文由运行时注入的密钥现算，所以这里没有任何写死的密文 —— 密钥一旦没接对，两侧会同时 退化成空表，对照仍会「相等」但下面的名字断言会立刻失败。
 */
class ModelProviderIT {
  private static final String PATH = "/api/v1/settings/model-providers";

  /** 夹具里三个提供方的 id，按 {@code (created_at, id)} 升序。 */
  private static final String[] IDS = {
    "5a000000-0000-0000-0000-000000000001",
    "5a000000-0000-0000-0000-000000000002",
    "5a000000-0000-0000-0000-000000000003"
  };

  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void adminListMatchesThePythonReference() throws Exception {
    JsonNode body = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(4, body.size(), body.toString());
    for (int index = 0; index < IDS.length; index++) {
      assertEquals(IDS[index], body.get(index).path("id").asText());
    }
    assertEquals("对齐样本-甲", body.get(0).path("name").asText());
    assertEquals(3, body.get(0).path("version").asInt());
    // settings 走 Pydantic 的 response_model，UTC 一律输出 Z；与 papers 的 +00:00 不是同一个串。
    assertEquals("2026-10-01T08:30:00Z", body.get(0).path("last_connection_tested_at").asText());
    assertEquals("2026-09-01T00:00:00Z", body.get(0).path("created_at").asText());
    assertEquals(
        "2026-10-02T00:00:00Z",
        body.get(0).path("models").get(0).path("price_updated_at").asText());
    assertTrue(body.get(1).path("connection_status").isNull());
  }

  @Test
  void headerProjectionComesFromTheDecryptedCiphertextAndLeaksNothing() throws Exception {
    JsonNode body = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    // 甲：按 key 排序的两个请求头，掩码一律 ****。
    JsonNode first = body.get(0);
    assertEquals(2, first.path("header_names").size());
    assertEquals("Authorization", first.path("header_names").get(0).asText());
    assertEquals("X-Api-Version", first.path("header_names").get(1).asText());
    assertEquals("****", first.path("header_masks").path("Authorization").asText());
    assertTrue(first.path("has_api_key").asBoolean());
    assertEquals("****0001", first.path("key_mask").asText());
    // 乙：非 ASCII 请求头名照样能解出来。
    assertEquals("X-备注", body.get(1).path("header_names").get(0).asText());
    assertFalse(body.get(1).path("has_api_key").asBoolean());
    // 丙：密文不是 Fernet，解不开时名字与掩码一起为空 —— 不给半个响应。
    assertEquals(0, body.get(2).path("header_names").size());
    assertEquals(0, body.get(2).path("header_masks").size());
    // 响应层语义：不支持推理的模型，级别与默认级别一起被强制成 off（库里存的是 [] 与 null）。
    JsonNode mini = first.path("models").get(1);
    assertEquals(1, mini.path("thinking_levels").size());
    assertEquals("off", mini.path("thinking_levels").get(0).asText());
    assertEquals("off", mini.path("default_thinking_level").asText());
    assertEquals("off", body.get(2).path("models").get(0).path("default_thinking_level").asText());
    // 密钥材料一个字都不能出现在响应里。
    String raw = body.toString();
    for (String secret :
        new String[] {"sk-fixture-provider-a-0001", "Bearer fixture-token-a", "fixture-token-a"}) {
      assertFalse(raw.contains(secret), "响应泄露了 " + secret);
    }
  }

  @Test
  void nonAdminIsRefusedWithPermissionDenied() throws Exception {
    JsonNode body = http.both(PATH, IsolatedHttp.CREATOR, "user", 403);
    assertEquals("PERMISSION_DENIED", body.path("error").path("code").asText());
    assertEquals("Administrator permission required", body.path("error").path("message").asText());
  }
}
