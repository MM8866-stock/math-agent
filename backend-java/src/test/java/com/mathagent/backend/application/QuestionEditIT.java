package com.mathagent.backend.application;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.support.IsolatedHttp;
import com.mathagent.backend.support.IsolatedPostgres;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.PreparedStatement;
import java.time.Duration;
import java.util.UUID;
import org.junit.jupiter.api.Test;

/**
 * S2-03 正式题版本化编辑的真实 HTTP 契约：用途控制锁 → 题目行锁 → 乐观锁 version → 差量更新 → 向量失效 → 题图替换 → 审计。
 *
 * <p>写请求只打 Java 候选（18001）：两端共用同一库，若对同一行先后写入，第二端会读到已改状态而必然冲突。写后状态再用 Python 参考 （18003）与 Java
 * 各读一次做投影对比，并用只读连接独立读回版本、审计、题图引用与向量行。
 *
 * <p>每个写场景使用不同的题目，避免同一夹具内相互污染：Q1 只做正文变更、Q3 做三态、Q4 做 no-op 与过期版本、Q5 只改题图角色。
 */
class QuestionEditIT {
  private static final String Q1 = "30000000-0000-0000-0000-000000000101";
  private static final String Q2 = "30000000-0000-0000-0000-000000000102";
  private static final String Q3 = "30000000-0000-0000-0000-000000000103";
  private static final String Q4 = "30000000-0000-0000-0000-000000000104";
  private static final String Q5 = "30000000-0000-0000-0000-000000000105";
  private static final String ABSENT = "30000000-0000-0000-0000-000000000099";
  private static final String ARTIFACT = "70000000-0000-0000-0000-000000000101";

  /** 由后端 venv 调用 question_fingerprint 生成，不是从 Java 实现反推。 */
  private static final String Q1_ORIGINAL_STEM = "3. 已知 a、b 为实数，求 a+b 的值。";

  private static final String Q1_PATCHED_STEM = "已知 a、b 为实数，求 a+b 与 a-b 的值。";
  private static final String Q1_PATCHED_FINGERPRINT =
      "54e60de8597189ce3c676524cdfa0e43348710a8ad8a69b0ead0dfbfe72f9cc5";
  private static final String Q5_ORIGINAL_FINGERPRINT =
      "c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void patchStemTextRecomputesFingerprintAndDeletesEmbedding() throws Exception {
    var db = new IsolatedPostgres();
    assertEquals(1, embeddingRows(db, Q1));
    int auditsBefore = questionAudits(db, Q1);
    JsonNode body =
        patch(
            Q1,
            "{\"version\":1,\"stem_text\":\"" + Q1_PATCHED_STEM + "\"}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals(Q1, body.path("id").asText());
    assertEquals(Q1_PATCHED_STEM, body.path("stem_text").asText());
    assertEquals(2, body.path("version").asInt());
    // 正文变化重算指纹，并把旧向量行在同一事务内删除。
    assertEquals(Q1_PATCHED_FINGERPRINT, body.path("content_fingerprint").asText());
    assertEquals(0, embeddingRows(db, Q1));
    // 未提交的字段保持原值。
    assertEquals("答案不唯一。", body.path("answer_text").asText());
    assertEquals(3, body.path("paper_count").asInt());
    assertEquals(2, version(db, Q1));
    assertEquals(auditsBefore + 1, questionAudits(db, Q1));
    assertEquals(
        canonical(
            "{\"stem_text\":{\"new\":\""
                + Q1_PATCHED_STEM
                + "\",\"old\":\""
                + Q1_ORIGINAL_STEM
                + "\"}}"),
        canonicalAuditChanges(db, Q1));
    // 写后状态两端投影一致。
    JsonNode readBack = http.both("/api/v1/questions/" + Q1, IsolatedHttp.CREATOR, "user", 200);
    assertEquals(Q1_PATCHED_STEM, readBack.path("stem_text").asText());
    assertEquals(2, readBack.path("version").asInt());
  }

  @Test
  void patchExplicitNullClearsFieldWhileOmittedFieldStaysUnchanged() throws Exception {
    var db = new IsolatedPostgres();
    int auditsBefore = questionAudits(db, Q3);
    JsonNode body =
        patch(Q3, "{\"version\":1,\"answer_text\":null}", IsolatedHttp.CREATOR, "user", 200);
    assertEquals(Q3, body.path("id").asText());
    assertTrue(body.path("answer_text").isNull());
    // 显式 null 清空该字段，缺失字段（solution_text）保持原值 —— 三态语义。
    assertEquals("代入 x=2 得 4。", body.path("solution_text").asText());
    assertEquals(2, body.path("version").asInt());
    assertEquals(2, version(db, Q3));
    assertEquals(auditsBefore + 1, questionAudits(db, Q3));
    assertEquals(
        canonical("{\"answer_text\":{\"new\":null,\"old\":\"4。\"}}"),
        canonicalAuditChanges(db, Q3));
    assertEquals(
        "代入 x=2 得 4。",
        http.both("/api/v1/questions/" + Q3, IsolatedHttp.CREATOR, "user", 200)
            .path("solution_text")
            .asText());
  }

  @Test
  void patchWithoutFieldChangesKeepsAuditChangesNull() throws Exception {
    var db = new IsolatedPostgres();
    int auditsBefore = questionAudits(db, Q4);
    String fingerprint = fingerprint(db, Q4);
    // 只提交 version，没有任何字段变化。
    JsonNode body = patch(Q4, "{\"version\":1}", IsolatedHttp.CREATOR, "user", 200);
    assertEquals(Q4, body.path("id").asText());
    // Python 无条件赋 updated_by，它从 NULL 变为请求身份，因此仍是脏行：版本递增但审计 changes 为 NULL。
    assertEquals(2, body.path("version").asInt());
    assertEquals(2, version(db, Q4));
    assertEquals(auditsBefore + 1, questionAudits(db, Q4));
    assertEquals("null", canonicalAuditChanges(db, Q4));
    assertEquals(fingerprint, body.path("content_fingerprint").asText());
    assertEquals(fingerprint, fingerprint(db, Q4));
  }

  @Test
  void staleVersionIsRejectedWithoutSideEffects() throws Exception {
    var db = new IsolatedPostgres();
    int before = version(db, Q4);
    int auditsBefore = questionAudits(db, Q4);
    String fingerprint = fingerprint(db, Q4);
    JsonNode body =
        patch(Q4, "{\"version\":99,\"stem_text\":\"过期版本写入\"}", IsolatedHttp.CREATOR, "user", 409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals("Question version conflict", body.path("error").path("message").asText());
    // 正文、版本、指纹与审计都不变。
    assertEquals(before, version(db, Q4));
    assertEquals(auditsBefore, questionAudits(db, Q4));
    assertEquals(fingerprint, fingerprint(db, Q4));
    assertEquals(
        "13、求 1+1 的值。",
        http.both("/api/v1/questions/" + Q4, IsolatedHttp.CREATOR, "user", 200)
            .path("stem_text")
            .asText());
  }

  @Test
  void patchFiguresRoleOnlyKeepsEmbeddingRow() throws Exception {
    var db = new IsolatedPostgres();
    assertEquals(1, embeddingRows(db, Q5));
    String embeddingBefore = embeddingDigest(db, Q5);
    JsonNode body =
        patch(
            Q5,
            "{\"version\":1,\"figures\":[{\"artifact_id\":\""
                + ARTIFACT
                + "\",\"path\":\"parity/figures/q5-stem.png\",\"role\":\"solution\"}]}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals(Q5, body.path("id").asText());
    assertEquals(2, body.path("version").asInt());
    // 题图角色不属于向量内容：指纹与旧向量行都必须原样保留。
    assertEquals(Q5_ORIGINAL_FINGERPRINT, body.path("content_fingerprint").asText());
    assertEquals(1, embeddingRows(db, Q5));
    assertEquals(embeddingBefore, embeddingDigest(db, Q5));
    assertEquals(1, figureReferences(db, Q5));
    assertEquals(1, body.path("figures").size());
    assertEquals("solution", body.path("figures").get(0).path("role").asText());
    assertEquals("parity/figures/q5-stem.png", body.path("figures").get(0).path("path").asText());
    // 写后状态两端投影一致。
    JsonNode readBack = http.both("/api/v1/questions/" + Q5, IsolatedHttp.CREATOR, "user", 200);
    assertEquals(1, readBack.path("figures").size());
    assertEquals("solution", readBack.path("figures").get(0).path("role").asText());
  }

  @Test
  void missingQuestionIs404() throws Exception {
    JsonNode body =
        patch(ABSENT, "{\"version\":1,\"stem_text\":\"不存在\"}", IsolatedHttp.CREATOR, "user", 404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
    assertEquals("Question not found", body.path("error").path("message").asText());
  }

  @Test
  void invalidQuestionTypeIsRejected() throws Exception {
    var db = new IsolatedPostgres();
    int before = version(db, Q2);
    int auditsBefore = questionAudits(db, Q2);
    JsonNode body =
        patch(
            Q2,
            "{\"version\":" + currentVersion(Q2) + ",\"question_type\":\"not_a_type\"}",
            IsolatedHttp.CREATOR,
            "user",
            400);
    assertEquals("VALIDATION_ERROR", body.path("error").path("code").asText());
    assertEquals(
        "Invalid question_type: 'not_a_type'", body.path("error").path("message").asText());
    assertEquals(before, version(db, Q2));
    assertEquals(auditsBefore, questionAudits(db, Q2));
  }

  @Test
  void choiceWithoutOptionsIsRejected() throws Exception {
    var db = new IsolatedPostgres();
    int before = version(db, Q2);
    int auditsBefore = questionAudits(db, Q2);
    JsonNode body =
        patch(
            Q2,
            "{\"version\":" + currentVersion(Q2) + ",\"question_type\":\"choice\"}",
            IsolatedHttp.CREATOR,
            "user",
            400);
    assertEquals("VALIDATION_ERROR", body.path("error").path("code").asText());
    assertEquals("Choice questions require options", body.path("error").path("message").asText());
    assertEquals(before, version(db, Q2));
    assertEquals(auditsBefore, questionAudits(db, Q2));
  }

  /** 配图必须指向真实存在且允许的图片产物；指向不存在的产物时与 Python 同码同消息，且不写入引用行。 */
  @Test
  void unknownFigureArtifactIsRejectedWithoutWriting() throws Exception {
    var db = new IsolatedPostgres();
    int before = version(db, Q2);
    int auditsBefore = questionAudits(db, Q2);
    JsonNode body =
        patch(
            Q2,
            "{\"version\":"
                + currentVersion(Q2)
                + ",\"figures\":[{\"artifact_id\":\"70000000-0000-0000-0000-000000000099\""
                + ",\"path\":\"parity/figures/missing.png\",\"role\":\"stem\"}]}",
            IsolatedHttp.CREATOR,
            "user",
            400);
    assertEquals("VALIDATION_ERROR", body.path("error").path("code").asText());
    assertEquals(
        "Question figures must reference existing image artifacts",
        body.path("error").path("message").asText());
    assertEquals(before, version(db, Q2));
    assertEquals(0, figureReferences(db, Q2));
  }

  /** Pydantic 的宽松整型：version 传数字串同样成立，与 Python 一致。 */
  @Test
  void laxStringVersionIsAccepted() throws Exception {
    var db = new IsolatedPostgres();
    int before = currentVersion(Q2);
    JsonNode body =
        patch(
            Q2,
            "{\"version\":\"" + before + "\",\"answer_text\":\"懒解析后的答案。\"}",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals(before + 1, body.path("version").asInt());
    assertEquals("懒解析后的答案。", body.path("answer_text").asText());
    assertEquals(before + 1, version(db, Q2));
  }

  /** 题干为 NBSP 这类 Java 不认的空白时同样按「纯空白」拒绝，与 Python 的 str.isspace 一致。 */
  @Test
  void blankStemTextIsRejectedForPythonWhitespace() throws Exception {
    var db = new IsolatedPostgres();
    int before = version(db, Q2);
    int auditsBefore = questionAudits(db, Q2);
    JsonNode body =
        patch(
            Q2,
            "{\"version\":" + currentVersion(Q2) + ",\"stem_text\":\" \"}",
            IsolatedHttp.CREATOR,
            "user",
            422);
    assertEquals("value_error", body.path("detail").get(0).path("type").asText());
    assertEquals("body", body.path("detail").get(0).path("loc").get(0).asText());
    assertEquals("stem_text", body.path("detail").get(0).path("loc").get(1).asText());
    assertEquals(before, version(db, Q2));
  }

  /** 请求体校验先于加锁：题目不存在也先返回 422，与 FastAPI 在进 handler 前整体校验一致。 */
  @Test
  void bodyValidationPrecedesLocks() throws Exception {
    JsonNode body = patch(ABSENT, "{}", IsolatedHttp.CREATOR, "user", 422);
    assertEquals("missing", body.path("detail").get(0).path("type").asText());
    assertEquals("version", body.path("detail").get(0).path("loc").get(1).asText());
  }

  /** 读当前版本：Q2 上既有写入用例也有只读用例，用实时版本避免用例顺序影响结果。 */
  private int currentVersion(String questionId) throws Exception {
    var response =
        http.request(
            IsolatedHttp.JAVA, "/api/v1/questions/" + questionId, IsolatedHttp.CREATOR, "user");
    assertEquals(200, response.statusCode(), response.body());
    return mapper.readTree(response.body()).path("version").asInt();
  }

  /** 只对 Java 候选发 PATCH，返回其响应体；写路径不能两端共用同一行。 */
  private JsonNode patch(String questionId, String json, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(
                URI.create(
                    "http://127.0.0.1:" + IsolatedHttp.JAVA + "/api/v1/questions/" + questionId))
            .timeout(Duration.ofSeconds(20))
            .header("Content-Type", "application/json")
            .header("Authorization", "Bearer " + http.token(userId, role))
            .method("PATCH", HttpRequest.BodyPublishers.ofString(json))
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
  }

  private int version(IsolatedPostgres db, String questionId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement("SELECT version FROM questions WHERE id = ?")) {
      statement.setObject(1, UUID.fromString(questionId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  private String fingerprint(IsolatedPostgres db, String questionId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement("SELECT content_fingerprint FROM questions WHERE id = ?")) {
      statement.setObject(1, UUID.fromString(questionId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getString(1);
      }
    }
  }

  private int questionAudits(IsolatedPostgres db, String questionId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement(
                "SELECT count(*) FROM audit_events WHERE action = 'question.updated'"
                    + " AND question_id = ?")) {
      statement.setObject(1, UUID.fromString(questionId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  private int embeddingRows(IsolatedPostgres db, String questionId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement(
                "SELECT count(*) FROM question_embeddings WHERE question_id = ?")) {
      statement.setObject(1, UUID.fromString(questionId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  /** 向量字节摘要：内容哈希加向量文本的 md5，用于证明「旧向量未被动过」。 */
  private String embeddingDigest(IsolatedPostgres db, String questionId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement(
                "SELECT content_hash || ':' || md5(embedding::text) FROM question_embeddings"
                    + " WHERE question_id = ?")) {
      statement.setObject(1, UUID.fromString(questionId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        String digest = rows.getString(1);
        assertNotNull(digest);
        return digest;
      }
    }
  }

  private int figureReferences(IsolatedPostgres db, String questionId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement(
                "SELECT count(*) FROM question_figure_references WHERE question_id = ?")) {
      statement.setObject(1, UUID.fromString(questionId));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  /** 审计 changes 的规范化文本；无变化时为 SQL NULL。 */
  private String canonicalAuditChanges(IsolatedPostgres db, String questionId) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement(
                "SELECT changes FROM audit_events WHERE action = 'question.updated'"
                    + " AND question_id = ? ORDER BY created_at DESC, id DESC LIMIT 1")) {
      statement.setObject(1, UUID.fromString(questionId));
      try (var rows = statement.executeQuery()) {
        if (!rows.next()) return "missing";
        String raw = rows.getString(1);
        return raw == null ? "null" : raw.replace(" ", "");
      }
    }
  }

  /** 去掉空白后的规范化文本：Postgres jsonb 文本无空格，期望值可能带空格。 */
  private static String canonical(String value) {
    return value.replace(" ", "");
  }
}
