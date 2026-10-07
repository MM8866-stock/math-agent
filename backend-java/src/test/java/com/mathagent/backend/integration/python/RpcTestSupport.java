package com.mathagent.backend.integration.python;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.support.IsolatedPostgres;
import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.time.Duration;
import java.time.Instant;
import java.util.Base64;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.TreeMap;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/** 隔离 IT 的只读工具：真实 HTTP、真实 HS256 令牌、独立读回与脱敏证据落盘。 */
final class RpcTestSupport {
  static final String ORIGIN = "http://127.0.0.1:18001";
  static final String USER = "00000000-0000-0000-0000-000000000002";
  static final String ADMIN = "00000000-0000-0000-0000-000000000001";
  static final String OTHER = "00000000-0000-0000-0000-000000000003";
  static final String JOB_SUCCEEDED = "50000000-0000-0000-0000-000000000001";
  static final String JOB_FAILED = "50000000-0000-0000-0000-000000000002";
  static final String JOB_PRIVATE = "50000000-0000-0000-0000-000000000003";
  static final String MISSING_JOB = "50000000-0000-0000-0000-000000000099";
  private static final ObjectMapper JSON = new ObjectMapper();
  private static final HttpClient CLIENT =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();

  private RpcTestSupport() {}

  /** 一次 HTTP 观察结果：状态码、原始正文与选取的响应头。 */
  record Response(int status, String body, Map<String, String> headers) {
    JsonNode json() throws IOException {
      return JSON.readTree(body);
    }
  }

  /** 用 JWT_SECRET 签发真实 HS256 令牌；密钥缺失或过短时直接失败。 */
  static String token(String userId, String role, Instant expiry) throws Exception {
    String secret = System.getenv("JWT_SECRET");
    if (secret == null || secret.length() < 32) {
      throw new IllegalStateException("ISOLATED_JWT_REQUIRED");
    }
    return sign(userId, role, expiry, secret);
  }

  /**
   * 用与 JWT_SECRET 不同的密钥签名：签名必然不匹配。
   *
   * <p>不能只改 base64url 的最后一个字符：那里只有 4 个有效位，改到填充位仍是同一签名。
   */
  static String forgedToken() throws Exception {
    return sign(USER, "user", Instant.now().plusSeconds(300), "f".repeat(64));
  }

  private static String sign(String userId, String role, Instant expiry, String secret)
      throws Exception {
    var encoder = Base64.getUrlEncoder().withoutPadding();
    String header =
        encoder.encodeToString(
            "{\"alg\":\"HS256\",\"typ\":\"JWT\"}".getBytes(StandardCharsets.UTF_8));
    String payload =
        encoder.encodeToString(
            JSON.writeValueAsBytes(
                Map.of("user_id", userId, "role", role, "exp", expiry.getEpochSecond())));
    String input = header + "." + payload;
    var mac = Mac.getInstance("HmacSHA256");
    mac.init(new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
    return input
        + "."
        + encoder.encodeToString(mac.doFinal(input.getBytes(StandardCharsets.UTF_8)));
  }

  /** 普通 user 令牌。 */
  static String userToken() throws Exception {
    return token(USER, "user", Instant.now().plusSeconds(300));
  }

  /** admin 令牌。 */
  static String adminToken() throws Exception {
    return token(ADMIN, "admin", Instant.now().plusSeconds(300));
  }

  /** 与当前用户不同的另一个 user 令牌，用于可见性断言。 */
  static String otherToken() throws Exception {
    return token(OTHER, "user", Instant.now().plusSeconds(300));
  }

  /** 不带关联 ID 的 GET。 */
  static Response get(String path, String bearer) throws Exception {
    return get(path, bearer, null);
  }

  /** 发起真实 GET；可附加 Bearer 与 X-Request-ID，返回状态、正文与 content-type。 */
  static Response get(String path, String bearer, String requestId) throws Exception {
    var builder = HttpRequest.newBuilder(URI.create(ORIGIN + path)).timeout(Duration.ofSeconds(20));
    if (bearer != null) {
      builder.header("Authorization", bearer);
    }
    if (requestId != null) {
      builder.header("X-Request-ID", requestId);
    }
    HttpResponse<String> response =
        CLIENT.send(builder.GET().build(), HttpResponse.BodyHandlers.ofString());
    Map<String, String> headers = new LinkedHashMap<>();
    response
        .headers()
        .firstValue("content-type")
        .ifPresent(value -> headers.put("content-type", value));
    return new Response(response.statusCode(), response.body(), headers);
  }

  /**
   * 发起真实 POST；可附加 Bearer 与 X-Request-ID。
   *
   * <p>非幂等入口在测试里**必须显式**调用一次，不能包重试 —— 自动重放会掩盖「提交丢失」的真实行为。
   */
  static Response post(String path, String bearer, String requestId, String json) throws Exception {
    var builder =
        HttpRequest.newBuilder(URI.create(ORIGIN + path))
            .timeout(Duration.ofSeconds(20))
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(json, StandardCharsets.UTF_8));
    if (bearer != null) {
      builder.header("Authorization", bearer);
    }
    if (requestId != null) {
      builder.header("X-Request-ID", requestId);
    }
    HttpResponse<String> response =
        CLIENT.send(builder.build(), HttpResponse.BodyHandlers.ofString());
    Map<String, String> headers = new LinkedHashMap<>();
    response
        .headers()
        .firstValue("content-type")
        .ifPresent(value -> headers.put("content-type", value));
    return new Response(response.statusCode(), response.body(), headers);
  }

  /** 发起真实 DELETE；可附加 Bearer 与 X-Request-ID。 */
  static Response delete(String path, String bearer, String requestId) throws Exception {
    var builder =
        HttpRequest.newBuilder(URI.create(ORIGIN + path)).timeout(Duration.ofSeconds(20)).DELETE();
    if (bearer != null) {
      builder.header("Authorization", bearer);
    }
    if (requestId != null) {
      builder.header("X-Request-ID", requestId);
    }
    HttpResponse<String> response =
        CLIENT.send(builder.build(), HttpResponse.BodyHandlers.ofString());
    Map<String, String> headers = new LinkedHashMap<>();
    response
        .headers()
        .firstValue("content-type")
        .ifPresent(value -> headers.put("content-type", value));
    return new Response(response.statusCode(), response.body(), headers);
  }

  /** 发起真实 GET 并取原始字节，用于图片等二进制响应。 */
  static HttpResponse<byte[]> binary(String path, String bearer, String requestId)
      throws Exception {
    var builder = HttpRequest.newBuilder(URI.create(ORIGIN + path)).timeout(Duration.ofSeconds(20));
    if (bearer != null) builder.header("Authorization", bearer);
    if (requestId != null) builder.header("X-Request-ID", requestId);
    return CLIENT.send(builder.GET().build(), HttpResponse.BodyHandlers.ofByteArray());
  }

  /** 给令牌加上 Bearer 前缀。 */
  static String bearer(String token) {
    return "Bearer " + token;
  }

  /** 新物理连接读回：全部 public 表、alembic 版本、storage 文件哈希与 Redis 键。 */
  static Map<String, String> snapshot() throws Exception {
    var database = new IsolatedPostgres();
    Map<String, String> result = new TreeMap<>();
    try (var connection = database.connect();
        var names = connection.createStatement();
        var tables =
            names.executeQuery(
                "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")) {
      while (tables.next()) {
        String table = tables.getString(1);
        if (!table.matches("[a-z_][a-z0-9_]*")) {
          throw new IllegalStateException("RPC_IT_TABLE");
        }
        try (var statement = connection.createStatement();
            var rows =
                statement.executeQuery(
                    "SELECT coalesce(jsonb_agg(row ORDER BY row::text)::text,'[]') FROM (SELECT to_jsonb(t) AS row FROM public.\""
                        + table
                        + "\" t) s")) {
          rows.next();
          result.put("db:" + table, rows.getString(1));
        }
      }
      try (var statement = connection.createStatement();
          var rows = statement.executeQuery("SELECT version_num FROM public.alembic_version")) {
        rows.next();
        result.put("alembic", rows.getString(1));
      }
    }
    try (var files = Files.walk(Path.of("/test-storage"))) {
      for (Path file : files.filter(Files::isRegularFile).sorted().toList()) {
        result.put(
            "file:" + file,
            HexFormat.of()
                .formatHex(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(file))));
      }
    }
    result.put("redis", redisState());
    return result;
  }

  /** 读取核心业务表的行数，用于“读路径零写入”断言。 */
  static Map<String, Long> tableCounts() throws Exception {
    var database = new IsolatedPostgres();
    Map<String, Long> counts = new LinkedHashMap<>();
    try (var connection = database.connect();
        var statement = connection.createStatement()) {
      for (String table :
          new String[] {"papers", "import_batches", "import_jobs", "audit_events"}) {
        try (var rows = statement.executeQuery("SELECT count(*) FROM public." + table)) {
          rows.next();
          counts.put(table, rows.getLong(1));
        }
      }
    }
    return counts;
  }

  /** Redis 键状态：读取任务通知计数的唯一事实源，RPC 只读路径不得新增键。 */
  static String redisState() throws Exception {
    Process process =
        new ProcessBuilder(
                "/usr/local/bin/python",
                "-c",
                "import json,redis;c=redis.Redis(host='redis',port=6379,db=1);"
                    + "print(json.dumps({'dbsize':c.dbsize(),'keys':sorted(k.decode() for k in c.keys())}))")
            .redirectErrorStream(true)
            .start();
    String output =
        new String(process.getInputStream().readAllBytes(), StandardCharsets.UTF_8).trim();
    process.waitFor();
    return output;
  }

  /** 把脱敏证据写入隔离目录，供 runner 校验。 */
  static void writeEvidence(String name, Map<String, Object> document) throws Exception {
    Path grant = Path.of(System.getenv("ISOLATED_POSTGRES_GRANT"));
    Path directory = grant.getParent().resolve("rpc-faults");
    Files.createDirectories(directory);
    Files.write(directory.resolve(name), JSON.writeValueAsBytes(document));
  }

  /** 把响应包成 {status, body} 证据信封。 */
  static Map<String, Object> envelope(Response response) throws Exception {
    return Map.of("status", response.status(), "body", response.json());
  }
}
