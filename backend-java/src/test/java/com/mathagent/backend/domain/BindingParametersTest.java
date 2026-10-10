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

/** 历史参数按用途投影；稀疏字段、数值变化不能改变参数类型或端点。 */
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
  void matchesApprovedPurposeProjectionFixtures() throws Exception {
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
  void sparseChatParametersNeverBecomeEmbeddingParameters() {
    for (String purpose : BindingParameters.CHAT_PURPOSES) {
      for (int timeout : new int[] {120, 300, 301, 600}) {
        JsonNode result =
            BindingParameters.resolve(
                purpose, JSON.createObjectNode().put("timeout_seconds", timeout));
        assertEquals("/chat/completions", result.path("api_path").asText(), purpose);
        assertEquals(timeout, result.path("timeout_seconds").asInt());
        assertTrue(!result.has("dimension"));
      }
    }
  }

  @Test
  void layoutDefaultDoesNotOverwriteHistoricalCapacity() {
    assertEquals(
        200000, BindingParameters.resolve("question_layout", null).path("max_input_chars").asInt());
    assertEquals(
        24000,
        BindingParameters.resolve(
                "question_layout", JSON.createObjectNode().put("max_input_chars", 24000))
            .path("max_input_chars")
            .asInt());
  }

  @Test
  void unknownPurposeAndEmbeddingWithChatFieldsFailClosed() {
    assertThrows(
        BindingParameters.InvalidParameters.class,
        () -> BindingParameters.resolve("unknown", null));
    assertThrows(
        BindingParameters.InvalidParameters.class,
        () ->
            BindingParameters.resolve(
                "question_embedding", JSON.createObjectNode().put("temperature", .5)));
  }

  @Test
  void overflowingIntegerCannotWrapIntoAValidBudget() {
    assertThrows(
        BindingParameters.InvalidParameters.class,
        () ->
            BindingParameters.resolve(
                "question_layout", JSON.createObjectNode().put("max_input_chars", 4294991296L)));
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
