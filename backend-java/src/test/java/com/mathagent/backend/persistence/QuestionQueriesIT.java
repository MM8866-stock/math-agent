package com.mathagent.backend.persistence;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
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
import java.sql.PreparedStatement;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import org.junit.jupiter.api.Test;

/**
 * S2-01 题目/关联读的数据库侧事实：每次观察都开新物理连接，读回不含 ORM 会话缓存。
 *
 * <p>专属库的测试账号是 SELECT-only，所以“读取期间另一事务修改配图”只能以被服务器 ACL 拒绝的并发写尝试来表达；这同时证明读投影不可能被半写入的行污染。
 */
class QuestionQueriesIT {
  private static final String Q1 = "30000000-0000-0000-0000-000000000101";
  private static final String P1 = "20000000-0000-0000-0000-000000000101";
  private static final String ORIGINAL_STEM = "3. 已知 a、b 为实数，求 a+b 的值。";
  private static final String DISPLAY_STEM = "已知 a、b 为实数，求 a+b 的值。";
  private static final List<String> READS =
      List.of(
          "/api/v1/questions?exam_year=2025",
          "/api/v1/questions?q=1",
          "/api/v1/questions?q=%25",
          "/api/v1/questions/" + Q1,
          "/api/v1/questions/" + Q1 + "/papers",
          "/api/v1/questions/" + Q1 + "/audit-events",
          "/api/v1/papers/" + P1 + "/questions",
          "/api/v1/papers/" + P1 + "/processing-history",
          "/api/v1/papers/" + P1 + "/audit-events");
  private static final List<String> OBSERVED =
      List.of(
          "audit_events",
          "question_embeddings",
          "question_candidates",
          "questions",
          "paper_questions",
          "question_figure_references",
          "processing_artifacts",
          "papers");
  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();

  @Test
  void readsNeverWriteAuditVectorsOrGeneratedColumns() throws Exception {
    var db = new IsolatedPostgres();
    for (String path : READS) {
      var before = snapshot(db);
      try {
        assertEquals(200, status(path, true), path);
      } finally {
        assertEquals(before, snapshot(db), "新连接读回 path=" + path);
      }
    }
    try (var connection = db.connect();
        var statement = connection.createStatement()) {
      // 生成列 stem_tsv 与 Identity 编号都不是空值，且上一步的逐表读回已证明它们未被改写。
      try (var rows =
          statement.executeQuery(
              "SELECT count(*) FROM questions WHERE stem_tsv IS NULL OR question_number IS NULL")) {
        assertTrue(rows.next());
        assertEquals(0, rows.getInt(1));
      }
      try (var rows = statement.executeQuery("SELECT count(*) FROM question_embeddings")) {
        assertTrue(rows.next());
        assertEquals(0, rows.getInt(1));
      }
      try (var rows = statement.executeQuery("SELECT count(*) FROM audit_events")) {
        assertTrue(rows.next());
        assertEquals(2, rows.getInt(1));
      }
    }
  }

  @Test
  void detailProjectionMatchesIndependentRowsAndKeepsDatabaseText() throws Exception {
    var db = new IsolatedPostgres();
    JsonNode body = get("/api/v1/questions/" + Q1, true, 200);
    assertEquals(DISPLAY_STEM, body.path("stem_text").asText());
    try (var connection = db.connect()) {
      try (PreparedStatement statement =
          connection.prepareStatement(
              "SELECT stem_text, version, question_number FROM questions WHERE id = ?")) {
        statement.setObject(1, UUID.fromString(Q1));
        try (var rows = statement.executeQuery()) {
          assertTrue(rows.next());
          // 展示层清洗只发生在响应里；数据库原文保持带原卷题号。
          assertEquals(ORIGINAL_STEM, rows.getString(1));
          assertEquals(1, rows.getInt(2));
          assertEquals(1, rows.getInt(3));
          assertFalse(rows.next());
        }
      }
      assertEquals(3, body.path("paper_count").asInt());
      try (PreparedStatement statement =
          connection.prepareStatement(
              "SELECT count(*) FROM paper_questions WHERE question_id = ?")) {
        statement.setObject(1, UUID.fromString(Q1));
        try (var rows = statement.executeQuery()) {
          assertTrue(rows.next());
          assertEquals(body.path("paper_count").asInt(), rows.getInt(1));
        }
      }
      try (PreparedStatement statement =
          connection.prepareStatement(
              "SELECT artifact_id::text, path, role FROM question_figure_references"
                  + " WHERE question_id = ? ORDER BY position")) {
        statement.setObject(1, UUID.fromString(Q1));
        try (var rows = statement.executeQuery()) {
          var committed = new ArrayList<String>();
          while (rows.next()) {
            committed.add(rows.getString(1) + "|" + rows.getString(2) + "|" + rows.getString(3));
          }
          assertEquals(3, committed.size());
          assertEquals(committed.toString(), figuresOf(body));
        }
      }
    }
  }

  @Test
  void readOnlyAccountCannotModifyQuestionsFiguresOrAuditRows() throws Exception {
    var db = new IsolatedPostgres();
    var before = snapshot(db);
    // 每条语句声明允许的服务器拒绝码：生成列 stem_tsv 直接写得到 428C9，其余由 ACL 以 42501 拒绝。
    List<Map.Entry<String, List<String>>> statements =
        List.of(
            Map.entry(
                "UPDATE questions SET stem_text = 'rewritten' WHERE id = '" + Q1 + "'::uuid",
                List.of("42501")),
            Map.entry(
                "UPDATE questions SET stem_tsv = to_tsvector('simple','x') WHERE id = '"
                    + Q1
                    + "'::uuid",
                List.of("42501", "428C9")),
            Map.entry(
                "UPDATE questions SET version = version + 1 WHERE id = '" + Q1 + "'::uuid",
                List.of("42501")),
            Map.entry(
                "INSERT INTO questions (question_type, stem_text, content_fingerprint, subject,"
                    + " quality_status, version, created_at, updated_at) VALUES ('subjective','x','"
                    + "f".repeat(64)
                    + "','math','active',1,now(),now())",
                List.of("42501")),
            Map.entry(
                "DELETE FROM question_figure_references WHERE question_id = '" + Q1 + "'::uuid",
                List.of("42501")),
            Map.entry(
                "UPDATE question_figure_references SET role = 'solution' WHERE question_id = '"
                    + Q1
                    + "'::uuid",
                List.of("42501")),
            Map.entry(
                "INSERT INTO audit_events (entity_type, entity_id, action) VALUES ('question','"
                    + Q1
                    + "'::uuid,'updated')",
                List.of("42501")));
    try (var connection = db.connect();
        var statement = connection.createStatement()) {
      for (Map.Entry<String, List<String>> attempt : statements) {
        try {
          statement.executeUpdate(attempt.getKey());
          throw new AssertionError("只读账号不得写入: " + attempt.getKey());
        } catch (java.sql.SQLException error) {
          // 服务器拒绝，而不是客户端 DSN 白名单。
          assertTrue(
              attempt.getValue().contains(error.getSQLState()),
              attempt.getKey() + " -> " + error.getSQLState());
        }
      }
    }
    assertEquals(before, snapshot(db));
  }

  @Test
  void concurrentReadsAndRefusedFigureWritesStayOnOneCommittedProjection() throws Exception {
    var db = new IsolatedPostgres();
    var committed = committedProjection(db);
    ExecutorService pool = Executors.newFixedThreadPool(8);
    try {
      List<Callable<String>> tasks = new ArrayList<>();
      for (int index = 0; index < 14; index++) tasks.add(() -> projectionOf(getDetail()));
      // 读取期间的并发修改尝试：只读角色没有写权限，因此不可能出现半提交的配图版本。
      for (int index = 0; index < 2; index++) tasks.add(() -> refusedFigureWrite(db));
      List<Future<String>> results = pool.invokeAll(tasks, 120, TimeUnit.SECONDS);
      var projections = new TreeSet<String>();
      int refused = 0;
      for (Future<String> result : results) {
        String value;
        try {
          value = result.get();
        } catch (ExecutionException error) {
          if (error.getCause() instanceof AssertionError assertion) throw assertion;
          throw error;
        }
        // 被服务器拒绝的并发写返回 REFUSED；它不是读投影，不能混进一致性集合。
        if (value.equals("REFUSED")) refused++;
        else projections.add(value);
      }
      assertEquals(2, refused, "并发写尝试必须都被服务器拒绝");
      assertEquals(1, projections.size(), "并发读必须返回同一个题目/配图版本");
      assertEquals(committed, projections.first());
    } finally {
      pool.shutdownNow();
    }
    assertEquals(committed, committedProjection(db));
  }

  /** 用只读账号尝试写入配图，返回服务器拒绝时的 SQLState。 */
  private String refusedFigureWrite(IsolatedPostgres db) throws Exception {
    try (var connection = db.connect();
        var statement = connection.createStatement()) {
      try {
        statement.executeUpdate(
            "UPDATE question_figure_references SET role = 'stem' WHERE question_id = '"
                + Q1
                + "'::uuid");
        throw new AssertionError("只读账号不得修改题图引用");
      } catch (java.sql.SQLException error) {
        assertEquals("42501", error.getSQLState());
      }
    }
    return "REFUSED";
  }

  /** 请求题目详情并返回原始正文。 */
  private String getDetail() throws Exception {
    return get("/api/v1/questions/" + Q1, true, 200).toString();
  }

  /** 响应里的题目版本与配图序列（Python 参考与 Java 候选必须给出同一个投影）。 */
  private String projectionOf(String body) throws Exception {
    JsonNode value = mapper.readTree(body);
    return value.path("version").asInt() + "|" + figuresOf(value);
  }

  /** 独立连接读回已提交的版本与配图行，作为投影一致性的外部依据。 */
  private String committedProjection(IsolatedPostgres db) throws Exception {
    try (var connection = db.connect()) {
      int version;
      try (PreparedStatement statement =
          connection.prepareStatement("SELECT version FROM questions WHERE id = ?")) {
        statement.setObject(1, UUID.fromString(Q1));
        try (var rows = statement.executeQuery()) {
          assertTrue(rows.next());
          version = rows.getInt(1);
        }
      }
      try (PreparedStatement statement =
          connection.prepareStatement(
              "SELECT artifact_id::text, path, role FROM question_figure_references"
                  + " WHERE question_id = ? ORDER BY position")) {
        statement.setObject(1, UUID.fromString(Q1));
        try (var rows = statement.executeQuery()) {
          var committed = new ArrayList<String>();
          while (rows.next()) {
            committed.add(rows.getString(1) + "|" + rows.getString(2) + "|" + rows.getString(3));
          }
          return version + "|" + committed;
        }
      }
    }
  }

  /** 提取详情中的题图引用数组。 */
  private String figuresOf(JsonNode value) {
    var figures = new ArrayList<String>();
    value
        .path("figures")
        .forEach(
            figure ->
                figures.add(
                    figure.path("artifact_id").asText()
                        + "|"
                        + figure.path("path").asText()
                        + "|"
                        + (figure.has("role") ? figure.path("role").asText() : "null")));
    return figures.toString();
  }

  /** 全表 JSONB 快照（新物理连接）；审计、向量与生成列都在其中。 */
  private Map<String, String> snapshot(IsolatedPostgres db) throws Exception {
    var result = new TreeMap<String, String>();
    try (var connection = db.connect();
        var statement = connection.createStatement()) {
      for (String table : OBSERVED) {
        assertTrue(table.matches("[a-z_][a-z0-9_]*"));
        try (var rows =
            statement.executeQuery(
                "SELECT coalesce(jsonb_agg(row ORDER BY row::text)::text,'[]') FROM (SELECT"
                    + " to_jsonb(t) AS row FROM public.\""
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

  private int status(String path, boolean auth) throws Exception {
    return request(path, auth).statusCode();
  }

  /** 请求给定路径并断言状态码，返回 JSON 正文。 */
  private JsonNode get(String path, boolean auth, int status) throws Exception {
    JsonNode reference = null;
    for (int port : new int[] {18003, 18001}) {
      var response = request("http://127.0.0.1:" + port + path, auth);
      assertEquals(status, response.statusCode(), "port=" + port + " path=" + path);
      var body = mapper.readTree(response.body());
      if (reference != null) assertEquals(reference, body, "Python/Java path=" + path);
      reference = body;
    }
    assertNotNull(reference);
    return reference;
  }

  /** 发起一次真实 HTTP 请求，可选附加 Bearer。 */
  private HttpResponse<String> request(String target, boolean auth) throws Exception {
    String path = target.startsWith("http") ? target : "http://127.0.0.1:18003" + target;
    var builder = HttpRequest.newBuilder(URI.create(path)).timeout(Duration.ofSeconds(20));
    if (auth) builder.header("Authorization", "Bearer " + token());
    return client.send(builder.GET().build(), HttpResponse.BodyHandlers.ofString());
  }

  /** 用 JWT_SECRET 手工签发 HS256 令牌。 */
  private String token() throws Exception {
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
                    "user_id", "11111111-1111-1111-1111-111111111111",
                    "role", "user",
                    "exp", Instant.now().plusSeconds(300).getEpochSecond())));
    var mac = Mac.getInstance("HmacSHA256");
    mac.init(new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
    String input = header + "." + payload;
    return input
        + "."
        + encoder.encodeToString(mac.doFinal(input.getBytes(StandardCharsets.UTF_8)));
  }
}
