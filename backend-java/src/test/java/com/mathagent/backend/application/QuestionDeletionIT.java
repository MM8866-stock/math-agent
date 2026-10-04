package com.mathagent.backend.application;

import static org.junit.jupiter.api.Assertions.assertEquals;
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
 * S2-07 正式题删除的真实 HTTP 契约：解除全部试卷引用后删本体，仅管理员可执行。
 *
 * <p>题库中的题目由多份试卷共享，删除会同时从每份试卷移除；响应返回被解除的试卷数量与 id 列表， 并用独立连接读回题目、引用与审计，证明删除不可撤销地生效。
 */
class QuestionDeletionIT {
  private static final String Q1 = "30000000-0000-0000-0000-000000000101";

  /** 无试卷关联的题目：权限用例用它，避免依赖 Q1 是否已被删除用例删掉。 */
  private static final String Q2 = "30000000-0000-0000-0000-000000000102";

  private static final String ABSENT = "30000000-0000-0000-0000-000000000099";

  private final ObjectMapper mapper = new ObjectMapper();
  private final HttpClient client =
      HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void deleteDetachesEveryPaperAndRemovesTheQuestion() throws Exception {
    var db = new IsolatedPostgres();
    int detachedBefore = relations(db, Q1);
    int deletedBefore = audits(db, "question.deleted");
    assertTrue(detachedBefore > 0, "夹具应给 Q1 关联多份试卷");
    JsonNode body = delete(Q1, IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(detachedBefore, body.path("detached_papers").asInt());
    assertEquals(detachedBefore, body.path("paper_ids").size());
    // 题目本体与全部试卷引用都消失，删除留下一条审计。
    assertEquals(0, questions(db, Q1));
    assertEquals(0, relations(db, Q1));
    assertEquals(deletedBefore + 1, audits(db, "question.deleted"));
  }

  @Test
  void deleteRequiresAdminAndChangesNothing() throws Exception {
    var db = new IsolatedPostgres();
    int deletedBefore = audits(db, "question.deleted");
    int relationsBefore = relations(db, Q2);
    JsonNode body = delete(Q2, IsolatedHttp.CREATOR, "user", 403);
    assertEquals("PERMISSION_DENIED", body.path("error").path("code").asText());
    assertEquals("Administrator permission required", body.path("error").path("message").asText());
    assertEquals(1, questions(db, Q2));
    assertEquals(relationsBefore, relations(db, Q2));
    assertEquals(deletedBefore, audits(db, "question.deleted"));
  }

  @Test
  void deleteMissingQuestionIs404() throws Exception {
    var db = new IsolatedPostgres();
    int deletedBefore = audits(db, "question.deleted");
    JsonNode body = delete(ABSENT, IsolatedHttp.ADMIN, "admin", 404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
    assertEquals("Question not found", body.path("error").path("message").asText());
    assertEquals(deletedBefore, audits(db, "question.deleted"));
  }

  /** 只对 Java 候选发 DELETE，返回响应体。 */
  private JsonNode delete(String questionId, String userId, String role, int status)
      throws Exception {
    var request =
        HttpRequest.newBuilder(
                URI.create(
                    "http://127.0.0.1:" + IsolatedHttp.JAVA + "/api/v1/questions/" + questionId))
            .timeout(Duration.ofSeconds(20))
            .header("Authorization", "Bearer " + http.token(userId, role))
            .DELETE()
            .build();
    var response = client.send(request, HttpResponse.BodyHandlers.ofString());
    assertEquals(status, response.statusCode(), response.body());
    return mapper.readTree(response.body());
  }

  private int questions(IsolatedPostgres db, String questionId) throws Exception {
    return countById(db, "SELECT count(*) FROM questions WHERE id = ?", questionId);
  }

  private int relations(IsolatedPostgres db, String questionId) throws Exception {
    return countById(db, "SELECT count(*) FROM paper_questions WHERE question_id = ?", questionId);
  }

  private int audits(IsolatedPostgres db, String action) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement =
            connection.prepareStatement("SELECT count(*) FROM audit_events WHERE action = ?")) {
      statement.setString(1, action);
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }

  private static int countById(IsolatedPostgres db, String sql, String id) throws Exception {
    try (var connection = db.connect();
        PreparedStatement statement = connection.prepareStatement(sql)) {
      statement.setObject(1, UUID.fromString(id));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next());
        return rows.getInt(1);
      }
    }
  }
}
