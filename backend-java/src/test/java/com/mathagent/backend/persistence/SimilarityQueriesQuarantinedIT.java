package com.mathagent.backend.persistence;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.mathagent.backend.support.IsolatedHttp;
import org.junit.jupiter.api.Test;

/**
 * S2-02 隔离命名空间前态：生效绑定的命名空间处于 quarantined 时相似题查询必须显式失败。
 *
 * <p>夹具 `stage2-review-quarantine-v1` 只改绑定状态；Python 参考与 Java 候选必须给出同一 503 与同一 details。
 */
class SimilarityQueriesQuarantinedIT {
  private static final String Q1 = "3c000000-0000-0000-0000-000000000101";
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void quarantinedNamespaceReturns503WithRetryableFalse() throws Exception {
    JsonNode body =
        http.both("/api/v1/questions/" + Q1 + "/similar", IsolatedHttp.CREATOR, "user", 503);
    assertEquals("EMBEDDING_NAMESPACE_QUARANTINED", body.path("error").path("code").asText());
    assertFalse(body.path("error").path("details").path("retryable").asBoolean());
    assertTrue(body.path("error").path("details").path("reprocess_required").asBoolean());
    assertTrue(body.path("items").isMissingNode());
  }
}
