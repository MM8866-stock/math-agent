/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/test/java/com/mathagent/backend/integration/outbound/PinnedHttpsClientTest.java）。
 */
package com.mathagent.backend.integration.outbound;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;

/** 出站请求报文的组装。连接与 TLS 握手部分依赖真实网络，由隔离 IT 覆盖；这里只验可离线判定的部分 —— 报文形状与请求体限额。 */
class PinnedHttpsClientTest {
  private static final ProviderTarget TARGET =
      new ProviderTarget("https://api.example.com/v1", "api.example.com", 443, List.of("8.8.8.8"));

  private static String text(byte[] payload) {
    return new String(payload, StandardCharsets.ISO_8859_1);
  }

  @Test
  void getRequestCarriesHostAndNoLength() throws Exception {
    String request =
        text(
            PinnedHttpsClient.buildRequest(
                TARGET, PinnedHttpsClient.Request.get("/v1/models", Map.of())));
    assertTrue(request.startsWith("GET /v1/models HTTP/1.1\r\n"), request);
    // Host 用主机名而不是钉扎的 IP：虚拟主机与 SNI 都靠它。
    assertTrue(request.contains("Host: api.example.com\r\n"), request);
    // 不接受压缩，否则响应限额会被压缩后的长度绕过。
    assertTrue(request.contains("Accept-Encoding: identity\r\n"), request);
    assertFalse(request.contains("Content-Length"), request);
    assertTrue(request.endsWith("\r\n\r\n"), request);
  }

  @Test
  void bodyRequestDeclaresItsLength() throws Exception {
    byte[] body = "{\"a\":1}".getBytes(StandardCharsets.UTF_8);
    String request =
        text(
            PinnedHttpsClient.buildRequest(
                TARGET,
                new PinnedHttpsClient.Request("POST", "/v1/chat/completions", Map.of(), body)));
    assertTrue(request.startsWith("POST /v1/chat/completions HTTP/1.1\r\n"), request);
    assertTrue(request.contains("Content-Length: " + body.length + "\r\n"), request);
    assertTrue(request.endsWith("{\"a\":1}"), request);
  }

  @Test
  void customHeadersOverrideDefaults() throws Exception {
    String request =
        text(
            PinnedHttpsClient.buildRequest(
                TARGET,
                new PinnedHttpsClient.Request(
                    "GET",
                    "/v1/models",
                    Map.of("Authorization", "Bearer k", "Accept", "application/json"),
                    new byte[0])));
    assertTrue(request.contains("Authorization: Bearer k\r\n"), request);
    assertTrue(request.contains("Accept: application/json\r\n"), request);
    // 默认头恰好出现一次，没有被自定义头覆盖成重复行。
    assertEquals(1, request.split("Host: ", -1).length - 1, request);
  }

  @Test
  void oversizedRequestIsRejectedBeforeSending() {
    byte[] tooBig = new byte[PinnedHttpsClient.MAX_REQUEST_BYTES + 1];
    assertThrows(
        PinnedHttpsClient.TransportFailure.class,
        () ->
            PinnedHttpsClient.buildRequest(
                TARGET,
                new PinnedHttpsClient.Request("POST", "/v1/chat/completions", Map.of(), tooBig)));
  }

  @Test
  void targetUsabilityReflectsResolvedAddresses() {
    assertTrue(PinnedHttpsClient.isUsable(TARGET));
    assertFalse(PinnedHttpsClient.isUsable(null));
    assertFalse(
        PinnedHttpsClient.isUsable(
            new ProviderTarget("https://api.example.com", "api.example.com", 443, List.of())));
    assertEquals("api.example.com -> 8.8.8.8", PinnedHttpsClient.describe(TARGET));
  }
}
