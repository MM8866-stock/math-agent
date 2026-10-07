package com.mathagent.backend.persistence;

import static org.junit.jupiter.api.Assertions.*;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.support.IsolatedPostgres;
import java.net.URI;
import java.net.http.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.*;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import org.hibernate.cfg.Configuration;
import org.junit.jupiter.api.Test;

/** Real, SELECT-only JPA and HTTP. Every observation uses a new physical connection. */
class PaperQueriesIT {
  private static final String P1 = "20000000-0000-0000-0000-000000000001";
  private static final String P2 = "20000000-0000-0000-0000-000000000003";
  private static final String P3 = "20000000-0000-0000-0000-000000000002";
  private final ObjectMapper mapper = new ObjectMapper();

  @Test
  void realJpaFiltersCountsOrderingAndNullDetail() throws Exception {
    var db = new IsolatedPostgres();
    var config = new Configuration().addAnnotatedClass(PaperEntity.class);
    config.setProperty("hibernate.connection.url", db.value("jdbc"));
    config.setProperty("hibernate.connection.username", db.value("user"));
    config.setProperty("hibernate.connection.password", db.value("password"));
    config.setProperty("hibernate.hbm2ddl.auto", "none");
    try (var factory = config.buildSessionFactory();
        var session = factory.openSession()) {
      session.setDefaultReadOnly(true);
      var queries = new PaperQueries(session);
      for (String q : new String[] {"", "%", "_", "\\", "中文", "absent"}) {
        var before = snapshot(db);
        try {
          var result = queries.list(new PaperFilters(q, null, null, null, null, null, null, 1, 20));
          List<String> expected =
              switch (q) {
                case "%" -> List.of(P1);
                case "_", "\\" -> List.of(P2);
                case "absent" -> List.of();
                default -> List.of(P2, P1);
              };
          assertEquals(expected, result.papers().stream().map(p -> p.getId().toString()).toList());
          assertEquals(expected.size(), result.total());
          for (var p : result.papers()) {
            assertEquals(Instant.parse("2026-01-01T00:00:00Z"), p.getCreatedAt().toInstant());
            assertNotNull(p.getCurrentResultJobId());
            assertEquals(1, p.getVersion());
          }
        } finally {
          assertEquals(before, snapshot(db));
        }
      }
      var before = snapshot(db);
      try {
        var detail = queries.detail(UUID.fromString(P3));
        assertNotNull(detail);
        assertNull(detail.paper().getCurrentResultJobId());
        assertNull(detail.paper().getExamYear());
        assertNull(detail.paper().getStandardFileId());
        assertEquals(7, detail.paper().getVersion());
      } finally {
        assertEquals(before, snapshot(db));
      }
    }
  }

  @Test
  void realHttpPagesLiteralFiltersNullsAndErrorsMatchPython() throws Exception {
    var db = new IsolatedPostgres();
    var all = get(db, "", true, 200);
    assertEquals(2, all.path("total").asInt());
    assertEquals(List.of(P2, P1), ids(all));
    assertEquals(List.of(P2), ids(get(db, "?page=1&page_size=1", true, 200)));
    assertEquals(List.of(P1), ids(get(db, "?page=2&page_size=1", true, 200)));
    for (String suffix : List.of("?page=3&page_size=1", "?page=101")) {
      var body = get(db, suffix, true, 200);
      assertEquals(2, body.path("total").asInt());
      assertEquals(List.of(), ids(body));
    }
    assertEquals(List.of(P1), ids(get(db, "?q=%25", true, 200)));
    assertEquals(List.of(P2), ids(get(db, "?q=_", true, 200)));
    assertEquals(List.of(P2), ids(get(db, "?q=%5C", true, 200)));
    var detail = get(db, "/" + P3, true, 200);
    for (String pointer :
        List.of(
            "/current_result_job_id",
            "/exam_year",
            "/source_info/source_title",
            "/source_info/standard_file_id")) {
      assertFalse(detail.at(pointer).isMissingNode(), pointer);
      assertTrue(detail.at(pointer).isNull(), pointer);
    }
    assertEquals(
        "RESOURCE_NOT_FOUND",
        get(db, "/20000000-0000-0000-0000-000000000099", true, 404).at("/error/code").asText());
    assertEquals("INVALID_TOKEN", get(db, "", false, 401).at("/error/code").asText());
    for (String suffix : List.of("?page=0", "?page=abc", "?page_size=101"))
      assertTrue(get(db, suffix, true, 422).path("detail").isArray());
  }

  /** 提取 items 中的 id 列表。 */
  private List<String> ids(JsonNode value) {
    var ids = new ArrayList<String>();
    value.path("items").forEach(item -> ids.add(item.path("id").asText()));
    return ids;
  }

  /** 依次请求参考与候选端口，比对响应并断言两侧数据库快照不变。 */
  private JsonNode get(IsolatedPostgres db, String suffix, boolean auth, int status)
      throws Exception {
    JsonNode reference = null;
    for (int port : new int[] {18003, 18001}) {
      var before = snapshot(db);
      try {
        var request =
            HttpRequest.newBuilder(
                    URI.create("http://127.0.0.1:" + port + "/api/v1/papers" + suffix))
                .timeout(java.time.Duration.ofSeconds(20));
        if (auth) request.header("Authorization", "Bearer " + token());
        var response =
            HttpClient.newHttpClient()
                .send(request.GET().build(), HttpResponse.BodyHandlers.ofString());
        assertEquals(status, response.statusCode(), suffix + " port=" + port);
        var body = mapper.readTree(response.body());
        if (reference != null) assertEquals(reference, body, suffix);
        reference = body;
      } finally {
        assertEquals(before, snapshot(db), suffix);
      }
    }
    return reference;
  }

  /** 用环境变量 JWT_SECRET 手工签发 HS256 令牌。 */
  private String token() throws Exception {
    var encoder = Base64.getUrlEncoder().withoutPadding();
    String input =
        encoder.encodeToString("{\"alg\":\"HS256\"}".getBytes(StandardCharsets.UTF_8))
            + "."
            + encoder.encodeToString(
                mapper.writeValueAsBytes(
                    Map.of(
                        "user_id",
                        "11111111-1111-1111-1111-111111111111",
                        "role",
                        "user",
                        "exp",
                        Instant.now().plusSeconds(300).getEpochSecond())));
    var mac = Mac.getInstance("HmacSHA256");
    mac.init(
        new SecretKeySpec(
            System.getenv("JWT_SECRET").getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
    return input
        + "."
        + encoder.encodeToString(mac.doFinal(input.getBytes(StandardCharsets.UTF_8)));
  }

  /** 读取全部 public 表内容与 storage 文件哈希，作为“未写入”的基线快照。 */
  private Map<String, String> snapshot(IsolatedPostgres db) throws Exception {
    var result = new TreeMap<String, String>();
    try (var connection = db.connect();
        var names = connection.createStatement();
        var tables =
            names.executeQuery(
                "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")) {
      while (tables.next()) {
        String table = tables.getString(1);
        assertTrue(table.matches("[a-z_][a-z0-9_]*"));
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
      for (Path file : files.filter(Files::isRegularFile).sorted().toList())
        result.put(
            "file:" + file,
            HexFormat.of()
                .formatHex(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(file))));
    }
    return result;
  }
}
