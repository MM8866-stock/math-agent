package com.mathagent.backend.support;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.util.Base64;
import java.util.Map;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * S2-02 隔离 IT 的共享 HTTP 与身份辅助：Python 参考（18003）先行，Java 候选（18001）必须给出同一响应。
 *
 * <p>身份用固定 UUID 表达：夹具的 `import_batches.created_by` 与工具验收身份一致，因此“创建者/非创建者”不依赖第三个验收身份。
 */
public final class IsolatedHttp {
  public static final int PYTHON = 18003;
  public static final int JAVA = 18001;

  /** 夹具中 MinerU 初始批次的创建者，也是工具 `user` 身份。 */
  public static final String CREATOR = "00000000-0000-0000-0000-000000000002";

  /** 夹具中另一个创建者：用于“非创建者不可见”。 */
  public static final String OTHER = "00000000-0000-0000-0000-0000000000a1";

  /** 管理员身份。 */
  public static final String ADMIN = "00000000-0000-0000-0000-000000000001";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();

  /** 两侧都请求并比较；返回 Python 参考体供逐字段断言。 */
  public JsonNode both(String path, String userId, String role, int status) throws Exception {
    JsonNode reference = null;
    for (int port : new int[] {PYTHON, JAVA}) {
      var response = request(port, path, userId, role);
      assertEquals(status, response.statusCode(), "port=" + port + " path=" + path);
      var body = mapper.readTree(response.body());
      if (reference != null) assertEquals(reference, body, "Python/Java path=" + path);
      reference = body;
    }
    assertNotNull(reference);
    return reference;
  }

  /**
   * 两侧都请求并比较，但比较前先按 {@code normalize} 归一化。
   *
   * <p>用于响应里带「当前时刻」的入口：Python 与 Java 各自取 now，微秒必然不同， 逐字节比较会假红。归一化必须只抹掉真正不确定的字段 —— 抹多了就等于放弃契约校验。
   */
  public JsonNode bothNormalized(
      String path,
      String userId,
      String role,
      int status,
      java.util.function.UnaryOperator<JsonNode> normalize)
      throws Exception {
    JsonNode reference = null;
    for (int port : new int[] {PYTHON, JAVA}) {
      var response = request(port, path, userId, role);
      assertEquals(status, response.statusCode(), "port=" + port + " path=" + path);
      var body = normalize.apply(mapper.readTree(response.body()));
      if (reference != null) assertEquals(reference, body, "Python/Java path=" + path);
      reference = body;
    }
    assertNotNull(reference);
    return reference;
  }

  /** 发起一次真实 HTTP GET，可选附加 Bearer。 */
  public HttpResponse<String> request(int port, String path, String userId, String role)
      throws Exception {
    var builder =
        HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
            .timeout(Duration.ofSeconds(20));
    if (userId != null) builder.header("Authorization", "Bearer " + token(userId, role));
    try {
      return client.send(builder.GET().build(), HttpResponse.BodyHandlers.ofString());
    } catch (java.io.IOException error) {
      // 不带端口的话，both() 的两条路径分不清是哪一侧没起来。
      throw new java.io.IOException(
          "HTTP_" + port + " path=" + path + " " + error.getClass().getSimpleName(), error);
    }
  }

  /**
   * 发起一次真实 HTTP GET 并取原始字节，用于文件响应。
   *
   * <p>不能复用返回 String 的重载：文件字节按字符串解码会破坏长度与摘要比较。
   */
  public HttpResponse<byte[]> binary(
      int port, String path, String userId, String role, String... headers) throws Exception {
    var builder =
        HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
            .timeout(Duration.ofSeconds(20));
    if (userId != null) builder.header("Authorization", "Bearer " + token(userId, role));
    for (int index = 0; index + 1 < headers.length; index += 2) {
      builder.header(headers[index], headers[index + 1]);
    }
    return client.send(builder.GET().build(), HttpResponse.BodyHandlers.ofByteArray());
  }

  /** 响应头的值，名字按小写匹配；缺失时返回 null。 */
  public static String header(HttpResponse<?> response, String name) {
    return response.headers().firstValue(name).orElse(null);
  }

  /** 字节的 sha256 十六进制摘要。 */
  public static String sha256(byte[] content) throws Exception {
    var digest = java.security.MessageDigest.getInstance("SHA-256");
    return java.util.HexFormat.of().formatHex(digest.digest(content));
  }

  /** 用 JWT_SECRET 手工签发 HS256 令牌。 */
  public String token(String userId, String role) throws Exception {
    String secret = System.getenv("JWT_SECRET");
    if (secret == null || secret.length() < 32) {
      throw new IllegalStateException("ISOLATED_JWT_REQUIRED");
    }
    var encoder = Base64.getUrlEncoder().withoutPadding();
    String header = encoder.encodeToString("{\"alg\":\"HS256\"}".getBytes(StandardCharsets.UTF_8));
    String payload =
        encoder.encodeToString(
            mapper.writeValueAsBytes(
                Map.of(
                    "user_id", userId,
                    "role", role,
                    "exp", Instant.now().plusSeconds(300).getEpochSecond())));
    var mac = Mac.getInstance("HmacSHA256");
    mac.init(new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
    String input = header + "." + payload;
    return input
        + "."
        + encoder.encodeToString(mac.doFinal(input.getBytes(StandardCharsets.UTF_8)));
  }
}
