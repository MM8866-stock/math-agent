/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/test/java/com/mathagent/backend/integration/outbound/PinnedHttpsClientHttpTest.java）。
 */
package com.mathagent.backend.integration.outbound;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.mathagent.backend.support.LocalHttpStub;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;

/**
 * 出站传输的 scheme 分流与 Host 头，**用真实本机 socket** 验证成功路径。
 *
 * <p>这是对已证实回归的守卫：{@code normalizePublicUrl} 已放行 {@code http}，但出站端曾无条件做 TLS 握手， 于是每一个 http
 * 目标都失败在握手，而失败被上层收敛成 {@code status=failed} —— 表面上像「上游连不上」， 实际是根本没发出去。这里用 127.0.0.1 上的本机替身证明 http
 * 目标能真正完成一次收发。
 *
 * <p>https 分支不放宽：把 https 目标指向明文替身必须失败在握手，绝不允许降级成明文。
 */
class PinnedHttpsClientHttpTest {
  private static final Duration TIMEOUT = Duration.ofSeconds(5);

  /** http 目标发到本机替身：真实 TCP 收发成功，路径与 Host 都对。 */
  @Test
  void plainHttpTargetCompletesARealExchange() throws Exception {
    try (LocalHttpStub stub = new LocalHttpStub()) {
      stub.respondJson(200, "{\"data\":[{\"id\":\"stub-model\"}]}");
      ProviderTarget target =
          new ProviderTarget(
              "http://127.0.0.1:" + stub.port() + "/v1",
              "127.0.0.1",
              stub.port(),
              List.of("127.0.0.1"));

      HttpResponseReader.Response response =
          new PinnedHttpsClient()
              .send(
                  target,
                  new PinnedHttpsClient.Request(
                      "GET",
                      PinnedHttpsClient.operationPath(target, "/models"),
                      Map.of("Authorization", "Bearer stub-key"),
                      new byte[0]),
                  TIMEOUT);

      assertEquals(200, response.status());
      assertTrue(response.text().contains("stub-model"), response.text());
      assertEquals(1, stub.count(), "应当恰好发一次请求");
      LocalHttpStub.Recorded recorded = stub.last();
      assertEquals("GET", recorded.method());
      // 基础路径 /v1 必须补上，且只补一次 —— 直接发 /models 是已证实的回归。
      assertEquals("/v1/models", recorded.path());
      // 非默认端口必须出现在 Host 里，否则虚拟主机路由会打错。
      assertEquals("127.0.0.1:" + stub.port(), recorded.header("host"));
      assertEquals("Bearer stub-key", recorded.header("authorization"));
    }
  }

  /** 解析层与传输层的接线：resolvePublic 出来的 http 目标能直接发出并成功。 */
  @Test
  void resolvedHttpTargetIsActuallyReachable() throws Exception {
    try (LocalHttpStub stub = new LocalHttpStub()) {
      stub.respondJson(200, "{\"ok\":true}");
      ProviderTarget target =
          new ProviderTargetResolver(5).resolvePublic("http://127.0.0.1:" + stub.port() + "/v1");
      assertEquals("http", PinnedHttpsClient.schemeOf(target.apiUrl()));
      assertEquals(stub.port(), target.port());

      HttpResponseReader.Response response =
          new PinnedHttpsClient()
              .send(
                  target,
                  PinnedHttpsClient.Request.get(
                      PinnedHttpsClient.operationPath(target, "/models"), Map.of()),
                  TIMEOUT);

      assertEquals(200, response.status());
      assertEquals(1, stub.count());
      assertEquals("/v1/models", stub.last().path());
    }
  }

  /** https 目标指向明文替身：必须失败，绝不降级成明文。 */
  @Test
  void httpsTargetToAPlainEndpointFailsRatherThanDowngrading() throws Exception {
    try (LocalHttpStub stub = new LocalHttpStub()) {
      ProviderTarget target =
          new ProviderTarget(
              "https://127.0.0.1:" + stub.port() + "/v1",
              "127.0.0.1",
              stub.port(),
              List.of("127.0.0.1"));

      assertThrows(
          IOException.class,
          () ->
              new PinnedHttpsClient()
                  .send(
                      target,
                      PinnedHttpsClient.Request.get(
                          PinnedHttpsClient.operationPath(target, "/models"), Map.of()),
                      TIMEOUT));
    }
  }

  /** 基础路径拼接：保留 /v1，且不做去重 —— 与 Python 的字符串相加逐字一致。 */
  @Test
  void operationPathKeepsTheBasePathAndAddsItExactlyOnce() {
    assertEquals(
        "http://127.0.0.1:11434/v1/models",
        PinnedHttpsClient.operationPath(target("http://127.0.0.1:11434/v1"), "/models"));
    assertEquals(
        "http://127.0.0.1:11434/v1/chat/completions",
        PinnedHttpsClient.operationPath(target("http://127.0.0.1:11434/v1"), "/chat/completions"));
    assertEquals(
        "http://127.0.0.1:11434/v1/embeddings",
        PinnedHttpsClient.operationPath(target("http://127.0.0.1:11434/v1"), "/embeddings"));
    // 根路径（normalizeBasePath 后是空串）：不能多出斜杠。
    assertEquals(
        "http://127.0.0.1:11434/models",
        PinnedHttpsClient.operationPath(target("http://127.0.0.1:11434"), "/models"));
    // 多段基础路径原样保留。
    assertEquals(
        "https://api.example.com/openai/v1/models",
        PinnedHttpsClient.operationPath(target("https://api.example.com/openai/v1"), "/models"));
    // 已带前缀的操作路径不会被当成相对段去掉。
    assertEquals(
        "http://127.0.0.1:11434/v1/v1/models",
        PinnedHttpsClient.operationPath(target("http://127.0.0.1:11434/v1"), "/v1/models"));
  }

  private static ProviderTarget target(String apiUrl) {
    return new ProviderTarget(apiUrl, "127.0.0.1", 11434, List.of("127.0.0.1"));
  }

  /** Host 头与 Python httpx 的 netloc 逐字一致：默认端口不带，非默认端口带，IPv6 带方括号。 */
  @Test
  void hostHeaderMatchesPythonNetloc() {
    assertEquals(
        "api.example.com", hostHeader("https://api.example.com/v1", "api.example.com", 443));
    assertEquals(
        "api.example.com:8443",
        hostHeader("https://api.example.com:8443/v1", "api.example.com", 8443));
    assertEquals("127.0.0.1:11434", hostHeader("http://127.0.0.1:11434/v1", "127.0.0.1", 11434));
    assertEquals("127.0.0.1", hostHeader("http://127.0.0.1/v1", "127.0.0.1", 80));
    // IPv6：方括号按 RFC 与 Python 一致，冒号主机名不能省括号。
    assertEquals("[::1]", hostHeader("http://[::1]/v1", "::1", 80));
    assertEquals("[::1]:11434", hostHeader("http://[::1]:11434/v1", "::1", 11434));
    assertEquals(
        "[2606:4700:4700::1111]:8443",
        hostHeader("https://[2606:4700:4700::1111]:8443/v1", "2606:4700:4700::1111", 8443));
  }

  /** scheme 取规范化地址里的一段；缺失时按 https 兜底。 */
  @Test
  void schemeComesFromTheNormalizedUrl() {
    assertEquals("http", PinnedHttpsClient.schemeOf("http://127.0.0.1:11434/v1"));
    assertEquals("https", PinnedHttpsClient.schemeOf("https://api.example.com/v1"));
    assertEquals("https", PinnedHttpsClient.schemeOf("api.example.com"));
    assertEquals("https", PinnedHttpsClient.schemeOf(null));
  }

  /** 报文里的 Host 走的是同一个规则，不是另写一份。 */
  @Test
  void requestLineCarriesTheComputedHost() throws Exception {
    ProviderTarget target =
        new ProviderTarget("http://[::1]:11434/v1", "::1", 11434, List.of("::1"));
    String request =
        new String(
            PinnedHttpsClient.buildRequest(
                target, PinnedHttpsClient.Request.get("/v1/models", Map.of())),
            StandardCharsets.ISO_8859_1);
    assertTrue(request.contains("Host: [::1]:11434\r\n"), request);
  }

  private static String hostHeader(String apiUrl, String hostname, int port) {
    return PinnedHttpsClient.hostHeader(
        new ProviderTarget(apiUrl, hostname, port, List.of(hostname)));
  }
}
