package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.support.IsolatedPostgres;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.Base64;
import java.util.HexFormat;
import java.util.Map;
import java.util.TreeMap;
import java.util.stream.Stream;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.MethodSource;

/** Source-golden verification, not a newly approved parity baseline. */
class RequestContractIT {
  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(java.time.Duration.ofSeconds(5)).build();
  private IsolatedPostgres database;

  /** 源 golden 用例表：每条给出路径、令牌种类、期望状态与期望 JSON 指针。 */
  static Stream<Arguments> cases() {
    var cases = new java.util.ArrayList<Arguments>();
    cases.add(Arguments.of("page_zero", "?page=0", "valid", 422, "/framework_422/page_zero"));
    cases.add(Arguments.of("page_abc", "?page=abc", "valid", 422, "/framework_422/page_abc"));
    cases.add(
        Arguments.of(
            "page_size_101", "?page_size=101", "valid", 422, "/framework_422/page_size_101"));
    cases.add(Arguments.of("uuid", "/not-a-uuid", "valid", 422, "/framework_422/uuid"));
    cases.add(Arguments.of("missing", "", "missing", 401, "/business_envelope/status_401/body"));
    cases.add(
        Arguments.of("expired", "", "expired", 401, "/business_envelope/status_401_expired/body"));
    cases.add(
        Arguments.of(
            "not_found",
            "/20000000-0000-0000-0000-000000000099",
            "valid",
            404,
            "/business_envelope/status_404/body"));
    for (String bad : new String[] {"bad", "none", "bad_user", "bad_role"})
      cases.add(Arguments.of(bad, "", bad, 401, ""));
    for (String query :
        new String[] {
          "page=101",
          "page=2147483648",
          "page=1&page=101",
          "page=0&page=101",
          "page_size=101&page_size=20",
          "page=01",
          "page=%2B1",
          "q=a&q=b"
        }) cases.add(Arguments.of(query, "?" + query, "valid", 200, ""));
    cases.add(
        Arguments.of(
            "duplicate_invalid", "?page=5&page=0", "valid", 422, "/framework_422/page_zero"));
    for (String id :
        new String[] {
          "20000000000000000000000000000099",
          "{20000000-0000-0000-0000-000000000099}",
          "urn:uuid:20000000-0000-0000-0000-000000000099",
          "AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA"
        })
      cases.add(
          Arguments.of(
              "uuid_valid_" + id,
              "/" + encode(id),
              "valid",
              404,
              "/business_envelope/status_404/body"));
    for (String id :
        new String[] {
          "abc",
          "a".repeat(31),
          "a".repeat(33),
          "g".repeat(32),
          "20000000_0000-0000-0000-000000000099",
          "2000000-00000-0000-0000-000000000099",
          "20000000-0000-0000-0000-00000000009",
          "{not-a-uuid}",
          "0-0-0-0-0",
          "URN:UUID:20000000-0000-0000-0000-000000000099",
          "{" + "a".repeat(32) + "}",
          "urn:uuid:" + "a".repeat(32)
        }) cases.add(Arguments.of("uuid_invalid_" + id, "/" + encode(id), "valid", 422, ""));
    return cases.stream();
  }

  private static String encode(String value) {
    return java.net.URLEncoder.encode(value, StandardCharsets.UTF_8).replace("+", "%20");
  }

  @ParameterizedTest(name = "{0}")
  @MethodSource("cases")
  void realHttpMatchesSourceGoldensAndPythonWithoutWrites(
      String name, String suffix, String auth, int status, String goldenPath) throws Exception {
    database = new IsolatedPostgres();
    JsonNode golden =
        mapper.readTree(getClass().getResourceAsStream("/contracts/stage1-http.json"));
    Instant expiry =
        auth.equals("expired") ? Instant.now().minusSeconds(60) : Instant.now().plusSeconds(300);
    String bearer =
        switch (auth) {
          case "missing" -> null;
          case "bad" -> "not-a-jwt";
          case "none" -> "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ4In0.";
          default ->
              token(
                  auth.equals("bad_user") ? "not-a-uuid" : "11111111-1111-1111-1111-111111111111",
                  auth.equals("bad_role") ? "root" : "user",
                  expiry);
        };
    check(
        "/api/v1/papers" + suffix,
        bearer,
        status,
        goldenPath.isEmpty() ? null : golden.at(goldenPath));
  }

  /** 对同一路径连续请求参考与候选端口，比对响应字段并断言两侧都未写入。 */
  private void check(String path, String token, int status, JsonNode expected) throws Exception {
    Map<String, String> before = snapshot();
    JsonNode reference = null;
    for (int port : new int[] {18003, 18001}) {
      var builder =
          HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
              .timeout(java.time.Duration.ofSeconds(20));
      if (token != null) builder.header("Authorization", "Bearer " + token);
      try {
        var response = client.send(builder.GET().build(), HttpResponse.BodyHandlers.ofString());
        assertEquals(status, response.statusCode(), "port=" + port + " path=" + path);
        JsonNode actual = mapper.readTree(response.body());
        if (expected != null) assertEquals(expected, actual, "source golden path=" + path);
        if (reference != null) assertEquals(reference, actual, "Python/Java path=" + path);
        reference = actual;
        if (status == 401)
          assertEquals("INVALID_TOKEN", actual.path("error").path("code").asText());
      } finally {
        assertEquals(before, snapshot(), "fresh physical DB/storage readback path=" + path);
      }
    }
  }

  private Map<String, String> snapshot() throws Exception {
    var result = new TreeMap<String, String>();
    try (var connection = database.connect();
        var names = connection.createStatement();
        var tables =
            names.executeQuery(
                "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")) {
      while (tables.next()) {
        String table = tables.getString(1);
        assertTrue(table.matches("[a-z_][a-z0-9_]*"));
        // Identifier is a validated catalog name, never an HTTP value.
        try (var statement = connection.createStatement();
            var rows =
                statement.executeQuery(
                    "SELECT coalesce(jsonb_agg(row ORDER BY row::text)::text,'[]') FROM (SELECT to_jsonb(t) AS row FROM public.\""
                        + table
                        + "\" t) s")) {
          assertTrue(rows.next());
          result.put("db:" + table, rows.getString(1));
        }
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
    return result;
  }

  private String token(String subject, String role, Instant expiry) throws Exception {
    String secret = System.getenv("JWT_SECRET");
    if (secret == null || secret.length() < 32)
      throw new IllegalStateException("ISOLATED_JWT_REQUIRED");
    var encoder = Base64.getUrlEncoder().withoutPadding();
    String header =
        encoder.encodeToString(
            "{\"alg\":\"HS256\",\"typ\":\"JWT\"}".getBytes(StandardCharsets.UTF_8));
    String payload =
        encoder.encodeToString(
            mapper.writeValueAsBytes(
                Map.of("user_id", subject, "role", role, "exp", expiry.getEpochSecond())));
    String input = header + "." + payload;
    var mac = Mac.getInstance("HmacSHA256");
    mac.init(new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
    return input
        + "."
        + encoder.encodeToString(mac.doFinal(input.getBytes(StandardCharsets.UTF_8)));
  }
}
