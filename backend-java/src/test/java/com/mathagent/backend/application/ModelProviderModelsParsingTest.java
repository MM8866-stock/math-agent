/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/test/java/com/mathagent/backend/application/ModelProviderModelsParsingTest.java）。
 */
package com.mathagent.backend.application;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;

/**
 * 模型清单解析的契约，取值全部由 Python 生成（`model-list.json`）。
 *
 * <p>上游形状千差万别：OpenAI 兼容的 {@code {data:[…]}}、部分自建网关的 {@code {models:[…]}}、
 * 还有直接给字符串数组的。去重按首次出现、顺序保留（部分网关按推荐度排序），超出上限即截断 —— 而「恰好等于上限」不算截断。
 */
class ModelProviderModelsParsingTest {
  private static final ObjectMapper JSON = new ObjectMapper();

  private static JsonNode vectors() throws IOException {
    try (InputStream stream =
        ModelProviderModelsParsingTest.class.getResourceAsStream("/model-list.json")) {
      assertTrue(stream != null, "model-list.json 必须在测试类路径上");
      return JSON.readTree(stream);
    }
  }

  @Test
  void parsingMatchesPython() throws Exception {
    JsonNode cases = vectors().get("cases");
    assertTrue(cases.size() > 0);
    for (JsonNode vector : cases) {
      JsonNode payload = vector.get("payload");
      JsonNode expected = vector.get("parsed");
      if (expected.has("error")) continue;
      var parsed = ModelProviderModelsService.parse(payload);
      List<String> ids = new ArrayList<>();
      for (var model : parsed.models()) ids.add(model.id());
      List<String> expectedIds = new ArrayList<>();
      for (JsonNode id : vector.get("ids")) expectedIds.add(id.asText());
      assertEquals(expectedIds, ids, payload.toString());
      assertEquals(vector.get("truncated").asBoolean(), parsed.truncated(), payload.toString());
    }
  }

  @Test
  void exactlyAtTheLimitIsNotTruncated() {
    // 恰好等于上限的清单不算截断 —— 按 size >= max 判断会把它误报成截断。
    var payload = JSON.createArrayNode();
    for (int index = 0; index < 500; index++)
      payload.add(JSON.createObjectNode().put("id", "m" + index));
    assertEquals(500, ModelProviderModelsService.parse(payload).models().size());
    assertTrue(!ModelProviderModelsService.parse(payload).truncated());
  }

  @Test
  void modelPathsMatchPython() throws Exception {
    for (JsonNode vector : vectors().get("paths")) {
      assertEquals(
          vector.get("path").asText(),
          ModelProviderModelsService.modelsPath(vector.get("api_style").asText(), "k"),
          vector.get("api_style").asText());
    }
  }
}
