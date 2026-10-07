/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/test/java/com/mathagent/backend/integration/outbound/ProviderTargetsTest.java）。
 */
package com.mathagent.backend.integration.outbound;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.io.InputStream;
import java.util.function.Function;
import org.junit.jupiter.api.Test;

/**
 * 出站目标校验的契约，取值全部由 Python 生成（`provider-targets.json`）。
 *
 * <p>这类校验最容易「看起来对」：{@code 172.32.0.1} 在私网段之外应当放行，{@code 3fff::1} 落在 Python 的文档段里应当拒绝，{@code
 * 100.64.0.1} 是运营商级 NAT 也要拒。判据只能是逐值对照， 不能靠归纳。
 */
class ProviderTargetsTest {
  private static final ObjectMapper JSON = new ObjectMapper();

  private static JsonNode vectors() throws IOException {
    try (InputStream stream =
        ProviderTargetsTest.class.getResourceAsStream("/provider-targets.json")) {
      assertTrue(stream != null, "provider-targets.json 必须在测试类路径上");
      return JSON.readTree(stream);
    }
  }

  private static void check(String group, Function<String, String> subject) throws IOException {
    JsonNode cases = vectors().get(group);
    assertTrue(cases.size() > 0, group);
    int accepted = 0;
    for (JsonNode vector : cases) {
      String input = vector.get("input").asText();
      if (vector.has("error")) {
        assertThrows(
            ProviderTargets.Rejected.class, () -> subject.apply(input), group + " " + input);
        continue;
      }
      String actual;
      try {
        actual = subject.apply(input);
      } catch (ProviderTargets.Rejected error) {
        // 断言消息要带输入，否则「本该放行却被拒」时看不出是哪个值。
        throw new AssertionError(group + " 本该放行却被拒: " + input);
      }
      assertEquals(vector.get("ok").asText(), actual, group + " " + input);
      accepted++;
    }
    assertTrue(accepted > 0, group + " 必须有放行样本，否则拒绝一切也能过");
  }

  @Test
  void addressAdmissionMatchesPython() throws Exception {
    check("addresses", ProviderTargets::publicAddress);
  }

  @Test
  void hostnameNormalizationMatchesPython() throws Exception {
    check("hostnames", ProviderTargets::normalizeHostname);
  }

  @Test
  void publicUrlNormalizationMatchesPython() throws Exception {
    check("urls", ProviderTargets::normalizePublicUrl);
  }

  @Test
  void basePathNormalizationMatchesPython() throws Exception {
    check("base_paths", ProviderTargets::normalizeBasePath);
  }

  @Test
  void ipv6LiteralsCanonicalizeLikeRfc5952() {
    // 回环地址本就该被 publicAddress 拒；这里验的是规范化，走 normalizeHostname。
    assertEquals("::1", ProviderTargets.normalizeHostname("0:0:0:0:0:0:0:1"));
    assertEquals("::", ProviderTargets.canonical(new byte[16]));
    assertEquals(
        "2606:4700:4700::1111", ProviderTargets.publicAddress("2606:4700:4700:0:0:0:0:1111"));
  }
}
