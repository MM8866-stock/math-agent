package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.mathagent.backend.support.IsolatedHttp;
import org.junit.jupiter.api.Test;

/**
 * J3-1c 模型绑定列表的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>每个用例都走 {@link IsolatedHttp#both}，Python 参考（18003）与 Java 候选（18001）必须给出同一响应。
 * 重点在两处：用途列表是**固定五个**（没有绑定的用途也要出现），以及 parameters 是响应层校验并补默认值后的 结果，成员选择按值而不按用途。
 */
class ModelBindingIT {
  private static final String PATH = "/api/v1/settings/model-bindings";

  /** 固定用途顺序，对照 Python 的 {@code [question_embedding, *CHAT_PURPOSES]}。 */
  private static final String[] PURPOSES = {
    "question_embedding",
    "question_split",
    "question_layout",
    "question_extract_vision",
    "question_extract_text",
    // main 注册的正式双路识别用途：绑定列表随之从 5 个变成 8 个。
    "question_recognize_independent",
    "question_recognition_compare",
    "question_recognition_recheck"
  };

  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void adminSeesEveryRegisteredPurposeInFixedOrder() throws Exception {
    JsonNode body = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(PURPOSES.length, body.size(), body.toString());
    for (int index = 0; index < PURPOSES.length; index++) {
      assertEquals(PURPOSES[index], body.get(index).path("purpose").asText());
    }
    // 题目向量：三个当前态齐全，versions 按 config_version 降序。
    JsonNode embedding = body.get(0);
    assertEquals(
        "5c000000-0000-0000-0000-000000000601", embedding.path("active").path("id").asText());
    assertEquals(
        "5c000000-0000-0000-0000-000000000602", embedding.path("ready").path("id").asText());
    assertEquals(
        "5c000000-0000-0000-0000-000000000603", embedding.path("draft").path("id").asText());
    assertEquals(3, embedding.path("versions").size());
    assertEquals(5, embedding.path("versions").get(0).path("config_version").asInt());
    assertEquals("quarantined", embedding.path("ready").path("namespace_state").asText());
    assertFalse(embedding.path("draft").path("enabled").asBoolean());
    // 只有题目向量带重建任务，且进度按 float 输出而不是 0.4000。
    assertEquals("running", embedding.path("latest_rebuild").path("status").asText());
    assertEquals(0.4, embedding.path("latest_rebuild").path("progress").asDouble(), 1e-9);
    assertTrue(embedding.path("latest_rebuild").path("completed_at").isNull());
    // 没有绑定的用途也要出现，且四个可空字段都是 null（逐题文本识别有一条草稿，见夹具）。
    for (int index : new int[] {3}) {
      JsonNode empty = body.get(index);
      assertTrue(empty.path("active").isNull());
      assertTrue(empty.path("ready").isNull());
      assertTrue(empty.path("draft").isNull());
      assertTrue(empty.path("latest_rebuild").isNull());
      assertEquals(0, empty.path("versions").size());
    }
    // 切题只有一条生效版本，题目定位只有一条草稿。
    assertEquals(
        "5c000000-0000-0000-0000-000000000604", body.get(1).path("active").path("id").asText());
    assertEquals(
        "5c000000-0000-0000-0000-000000000605", body.get(2).path("draft").path("id").asText());
  }

  @Test
  void parametersAreValidatedAndDefaultedByTheResponseLayer() throws Exception {
    JsonNode body = http.both(PATH, IsolatedHttp.ADMIN, "admin", 200);
    JsonNode embedding = body.get(0);
    // 空参数补全题目向量默认值。
    JsonNode active = embedding.path("active").path("parameters");
    assertEquals(1024, active.path("dimension").asInt());
    assertEquals("/embeddings", active.path("api_path").asText());
    assertEquals("question-v1", active.path("vector_text_version").asText());
    // 给了的字段保留原值。
    assertEquals(32, embedding.path("ready").path("parameters").path("batch_size").asInt());
    // 草稿只给了 timeout_seconds=301：超出 embedding 上限，智能并集退到切题参数。
    JsonNode draft = embedding.path("draft").path("parameters");
    assertFalse(draft.has("vector_text_version"), draft.toString());
    assertEquals(301, draft.path("timeout_seconds").asInt());
    assertEquals(4096, draft.path("max_output_tokens").asInt());
    // 切题绑定的 temperature 原样保留，其余补默认值。
    JsonNode split = body.get(1).path("active").path("parameters");
    assertEquals(0.3, split.path("temperature").asDouble(), 1e-9);
    assertEquals("json_object", split.path("response_format").asText());
    // 题目定位的空参数同样落到 embedding 成员 —— 与用途无关，只看能不能过第一个模型。
    assertEquals(
        "question-v1",
        body.get(2).path("draft").path("parameters").path("vector_text_version").asText());
  }

  @Test
  void nonAdminIsRefusedWithPermissionDenied() throws Exception {
    JsonNode body = http.both(PATH, IsolatedHttp.CREATOR, "user", 403);
    assertEquals("PERMISSION_DENIED", body.path("error").path("code").asText());
    assertEquals("Administrator permission required", body.path("error").path("message").asText());
  }
}
