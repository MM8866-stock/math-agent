/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/test/java/com/mathagent/backend/domain/BindingParametersTest.java）。
 */
package com.mathagent.backend.domain;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.io.InputStream;
import org.junit.jupiter.api.Test;

/**
 * 绑定参数投影的契约，取值全部由 Python 生成（`binding-parameters.json`）。
 *
 * <p>重点在两处容易做错的地方：智能并集**按值**选成员而不是按用途（`timeout_seconds` 300 走 embedding、 301 走
 * split），以及对话补全用途会先按切题字段过滤（所以 `{temperature, batch_size}` 过滤后只剩 `temperature`，能过 split 而不是报错）。
 */
class BindingParametersTest {
  private static final ObjectMapper JSON = new ObjectMapper();

  private static JsonNode vectors() throws IOException {
    try (InputStream stream =
        BindingParametersTest.class.getResourceAsStream("/binding-parameters.json")) {
      assertTrue(stream != null, "binding-parameters.json 必须在测试类路径上");
      return JSON.readTree(stream);
    }
  }

  @Test
  void matchesPythonProjection() throws Exception {
    JsonNode cases = vectors().get("cases");
    assertTrue(cases.size() > 0);
    for (JsonNode vector : cases) {
      String name = vector.get("name").asText();
      String purpose = vector.get("purpose").asText();
      JsonNode stored = vector.get("stored");
      if (vector.has("error")) {
        assertThrows(
            BindingParameters.InvalidParameters.class,
            () -> BindingParameters.resolve(purpose, stored),
            name);
        continue;
      }
      JsonNode resolved = BindingParameters.resolve(purpose, stored);
      assertEquals(vector.get("resolved"), resolved, name);
      boolean embedding = resolved.has("vector_text_version");
      assertEquals("embedding".equals(vector.get("member").asText()), embedding, name);
    }
  }

  @Test
  void missingParametersBehaveLikeAnEmptyObject() throws Exception {
    JsonNode empty = BindingParameters.resolve(BindingParameters.QUESTION_EMBEDDING_PURPOSE, null);
    JsonNode object =
        BindingParameters.resolve(
            BindingParameters.QUESTION_EMBEDDING_PURPOSE, JSON.createObjectNode());
    assertEquals(object, empty);
    assertEquals(1024, empty.path("dimension").asInt());
  }

  @Test
  void coversEveryRegisteredPurpose() {
    // main 注册了三个正式双路识别用途，清单从 5 个变成 8 个。
    assertEquals(8, BindingParameters.PURPOSES.size());
    assertEquals(BindingParameters.QUESTION_EMBEDDING_PURPOSE, BindingParameters.PURPOSES.get(0));
    assertTrue(
        BindingParameters.CHAT_PURPOSES.containsAll(BindingParameters.PURPOSES.subList(1, 8)));
  }
}
