/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/test/java/com/mathagent/backend/integration/outbound/ProviderOperationsTest.java）。
 */
package com.mathagent.backend.integration.outbound;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.io.InputStream;
import org.junit.jupiter.api.Test;

/**
 * 出站操作路径与凭据校验的契约，取值全部由 Python 生成（`provider-operations.json`）。
 *
 * <p>这三块是「请求能打到哪、能不能带凭据」的判据：路径不能由调用方自由指定， 凭据必须与鉴权模式匹配。判据同样只能逐值对照。
 */
class ProviderOperationsTest {
  private static final ObjectMapper JSON = new ObjectMapper();

  private static JsonNode vectors() throws IOException {
    try (InputStream stream =
        ProviderOperationsTest.class.getResourceAsStream("/provider-operations.json")) {
      assertTrue(stream != null, "provider-operations.json 必须在测试类路径上");
      return JSON.readTree(stream);
    }
  }

  @Test
  void operationPathsMatchPython() throws Exception {
    int accepted = 0;
    for (JsonNode vector : vectors().get("operation_paths")) {
      String operation = vector.get("operation").asText();
      JsonNode path = vector.get("api_path");
      String apiPath = path.isNull() ? null : path.asText();
      if (vector.has("error")) {
        assertThrows(
            ProviderTargets.Rejected.class,
            () -> ProviderTargets.validateOperationPath(operation, apiPath),
            operation + " " + apiPath);
        continue;
      }
      assertEquals(
          vector.get("ok").asText(),
          ProviderTargets.validateOperationPath(operation, apiPath),
          operation);
      accepted++;
    }
    assertTrue(accepted > 0, "必须有放行样本");
  }

  @Test
  void targetReferencesMatchPython() throws Exception {
    for (JsonNode vector : vectors().get("target_references")) {
      String targetId = vector.get("target_id").asText();
      if (vector.has("error")) {
        assertThrows(
            ProviderTargets.Rejected.class,
            () -> ProviderTargets.targetReference(targetId),
            targetId);
        continue;
      }
      assertEquals(vector.get("ok").asText(), ProviderTargets.targetReference(targetId), targetId);
    }
  }

  @Test
  void referenceIdsMatchPython() throws Exception {
    for (JsonNode vector : vectors().get("reference_ids")) {
      String reference = vector.get("reference").asText();
      if (vector.has("error")) {
        assertThrows(
            ProviderTargets.Rejected.class,
            () -> ProviderTargets.referenceTargetId(reference),
            reference);
        continue;
      }
      JsonNode expected = vector.get("ok");
      if (expected.isNull()) {
        assertNull(ProviderTargets.referenceTargetId(reference), reference);
      } else {
        assertEquals(expected.asText(), ProviderTargets.referenceTargetId(reference), reference);
      }
    }
  }

  @Test
  void credentialsMatchPythonForPublicTargets() throws Exception {
    for (JsonNode vector : vectors().get("credentials")) {
      String credential = vector.get("credential").asText();
      if (vector.has("error")) {
        assertThrows(
            ProviderTargets.Rejected.class,
            () -> ProviderTargets.validateCredential("https://api.example.com", credential),
            credential);
        continue;
      }
      ProviderTargets.validateCredential("https://api.example.com", credential);
    }
  }

  @Test
  void deploymentTargetsAreRejectedRatherThanSilentlyAllowed() {
    // 部署目标不在模型提供方路由的可达面上，未移植就必须显式拒绝。
    assertThrows(
        ProviderTargets.Rejected.class,
        () -> ProviderTargets.validateCredential("target://abc", ""));
  }
}
