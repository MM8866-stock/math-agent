package com.mathagent.backend.persistence;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.mathagent.backend.support.IsolatedHttp;
import org.junit.jupiter.api.Test;

/**
 * S2-02 无绑定前态：没有任何生效嵌入绑定时相似题查询必须返回 422 而不是空结果。
 *
 * <p>夹具 `stage2-review-unbound-v1` 不含任何 model_* 行；Python 参考与 Java 候选必须给出同一错误码。
 */
class SimilarityQueriesUnboundIT {
  private static final String Q1 = "3c000000-0000-0000-0000-000000000101";
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void missingActiveBindingReturns422() throws Exception {
    JsonNode body =
        http.both("/api/v1/questions/" + Q1 + "/similar", IsolatedHttp.CREATOR, "user", 422);
    assertEquals("MODEL_NOT_CONFIGURED", body.path("error").path("code").asText());
    assertTrue(body.path("items").isMissingNode());
  }
}
