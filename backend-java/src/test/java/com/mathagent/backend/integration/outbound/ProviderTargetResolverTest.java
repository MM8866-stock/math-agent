/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/test/java/com/mathagent/backend/integration/outbound/ProviderTargetResolverTest.java）。
 */
package com.mathagent.backend.integration.outbound;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.util.List;
import org.junit.jupiter.api.Test;

/**
 * 解析层的准入行为。
 *
 * <p>刻意只用**不依赖外网**的样本：IP 字面量走短路分支，域名用 {@code .invalid}（RFC 2606 保证 永不解析）。因此本类在隔离环境里也能确定地跑，不会因为某台
 * DNS 的行为不同而时红时绿。
 */
class ProviderTargetResolverTest {
  private final ProviderTargetResolver resolver = new ProviderTargetResolver(5);

  @Test
  void literalAddressSkipsDnsAndIsValidated() {
    ProviderTarget target = resolver.resolvePublic("https://8.8.8.8/v1");
    assertEquals("https://8.8.8.8/v1", target.apiUrl());
    assertEquals("8.8.8.8", target.hostname());
    assertEquals(443, target.port());
    assertEquals(List.of("8.8.8.8"), target.addresses());
  }

  @Test
  void privateLiteralIsRejectedBeforeAnyResolution() {
    assertThrows(
        ProviderTargets.Rejected.class, () -> resolver.resolvePublic("https://10.0.0.1/v1"));
    assertThrows(ProviderTargets.Rejected.class, () -> resolver.resolvePublic("https://[::1]/v1"));
  }

  @Test
  void unresolvableHostIsRejectedRatherThanSkipped() {
    // 解析不出来就不放行 —— 不能降级成「超时就跳过校验」。
    assertThrows(
        ProviderTargets.Rejected.class,
        () -> resolver.resolvePublic("https://nonexistent.example.invalid/v1"));
  }

  @Test
  void syntaxIsRejectedBeforeResolution() {
    for (String bad :
        new String[] {
          "http://8.8.8.8/v1", "https://8.8.8.8:8443/v1", "https://user@8.8.8.8/v1", "not a url"
        }) {
      assertThrows(ProviderTargets.Rejected.class, () -> resolver.resolvePublic(bad), bad);
    }
  }
}
