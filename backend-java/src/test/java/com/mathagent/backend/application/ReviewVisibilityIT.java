package com.mathagent.backend.application;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.mathagent.backend.support.IsolatedHttp;
import com.mathagent.backend.support.IsolatedPostgres;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import org.junit.jupiter.api.Test;

/**
 * S2-02 审核读取的真实 HTTP 契约：可见性矩阵、来源上下文与重复候选。
 *
 * <p>每个请求先取 Python 参考（18003）再取 Java 候选（18001），两侧 JSON 必须逐字节等价；期望值以 Python 实现为准，不用 Java 输出反推。
 */
class ReviewVisibilityIT {
  private static final String C1 = "4c000000-0000-0000-0000-000000000101";
  private static final String C2 = "4c000000-0000-0000-0000-000000000102";
  private static final String C3 = "4c000000-0000-0000-0000-000000000103";
  private static final String C4 = "4c000000-0000-0000-0000-000000000104";
  private static final String C5 = "4c000000-0000-0000-0000-000000000105";
  private static final String C7 = "4c000000-0000-0000-0000-000000000107";
  private static final String C8 = "4c000000-0000-0000-0000-000000000108";
  private static final String C9 = "4c000000-0000-0000-0000-000000000109";
  private static final String C10 = "4c000000-0000-0000-0000-000000000110";
  private static final String ABSENT = "4c000000-0000-0000-0000-0000000001ff";
  private static final String Q1 = "3c000000-0000-0000-0000-000000000101";
  private static final String Q2 = "3c000000-0000-0000-0000-000000000102";
  private static final String Q6 = "3c000000-0000-0000-0000-000000000106";
  private static final String P1 = "2c000000-0000-0000-0000-000000000101";
  private static final String P2 = "2c000000-0000-0000-0000-000000000102";
  private static final String P3 = "2c000000-0000-0000-0000-000000000103";
  private static final String P5 = "2c000000-0000-0000-0000-000000000105";
  private static final String R2 = "7c000000-0000-0000-0000-000000000102";
  private static final List<String> OBSERVED =
      List.of(
          "question_candidates",
          "question_embeddings",
          "questions",
          "paper_questions",
          "audit_events",
          "model_bindings");
  private static final List<String> READS =
      List.of(
          "/api/v1/reviews",
          "/api/v1/reviews?route=required",
          "/api/v1/reviews?route=provisional",
          "/api/v1/question-candidates/" + C2 + "/review-context",
          "/api/v1/question-candidates/" + C10 + "/review-context",
          "/api/v1/questions/" + Q1 + "/duplicate-candidates",
          "/api/v1/questions/" + Q2 + "/duplicate-candidates",
          "/api/v1/questions/" + Q1 + "/similar");
  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void reviewListShowsOnlyVisibleCandidatesForCreator() throws Exception {
    JsonNode body = http.both("/api/v1/reviews", IsolatedHttp.CREATOR, "user", 200);
    assertEquals(4, body.path("total").asInt());
    assertEquals(1, body.path("page").asInt());
    assertEquals(20, body.path("page_size").asInt());
    assertEquals(List.of(C1, C2, C8, C10), ids(body));
    JsonNode legacy = body.path("items").get(0);
    assertEquals("required", legacy.path("review_route").asText());
    assertEquals("review_required", legacy.path("status").asText());
    assertEquals("已知 a、b 为实数，求 a+b 的值。", legacy.path("stem_text").asText());
    assertEquals("3", legacy.path("question_no").asText());
    assertEquals(P1, legacy.path("paper_id").asText());
    assertTrue(legacy.path("question_id").isNull());
    assertTrue(legacy.path("quality_status").isNull());
    assertEquals(1, legacy.path("version").asInt());
    assertEquals(P2, body.path("items").get(1).path("paper_id").asText());
    assertEquals(P5, body.path("items").get(2).path("paper_id").asText());
    JsonNode provisional = body.path("items").get(3);
    assertEquals("provisional", provisional.path("review_route").asText());
    assertEquals("approved", provisional.path("status").asText());
    assertEquals(Q6, provisional.path("question_id").asText());
    assertEquals("provisional", provisional.path("quality_status").asText());
    assertTrue(body.path("error").isMissingNode());
  }

  @Test
  void reviewListRequiredRouteExcludesProvisional() throws Exception {
    JsonNode body = http.both("/api/v1/reviews?route=required", IsolatedHttp.CREATOR, "user", 200);
    assertEquals(3, body.path("total").asInt());
    assertEquals(List.of(C1, C2, C8), ids(body));
    for (JsonNode item : body.path("items")) {
      assertEquals("required", item.path("review_route").asText());
    }
  }

  @Test
  void reviewListProvisionalRouteOnly() throws Exception {
    JsonNode body =
        http.both("/api/v1/reviews?route=provisional", IsolatedHttp.CREATOR, "user", 200);
    assertEquals(1, body.path("total").asInt());
    assertEquals(List.of(C10), ids(body));
    JsonNode item = body.path("items").get(0);
    assertEquals("provisional", item.path("review_route").asText());
    assertEquals(Q6, item.path("question_id").asText());
    assertEquals("provisional", item.path("quality_status").asText());
  }

  @Test
  void reviewListShowsReprocessAndForeignCandidatesForAdmin() throws Exception {
    JsonNode body = http.both("/api/v1/reviews", IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(6, body.path("total").asInt());
    assertEquals(List.of(C1, C2, C3, C7, C8, C10), ids(body));
    assertFalse(ids(body).contains(C4));
    assertFalse(ids(body).contains(C5));
  }

  @Test
  void reviewContextReturnsCandidateAndNullFormalQuestion() throws Exception {
    JsonNode body =
        http.both(
            "/api/v1/question-candidates/" + C2 + "/review-context",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals(C2, body.path("candidate").path("id").asText());
    assertEquals("review_required", body.path("candidate").path("status").asText());
    assertEquals("subjective", body.path("candidate").path("question_type").asText());
    assertEquals("5. MinerU 初始候选。", body.path("candidate").path("stem_text").asText());
    assertEquals("5", body.path("candidate").path("question_no").asText());
    assertEquals(
        "mineru-region-v1",
        body.path("candidate").path("split_evidence").path("pipeline_version").asText());
    assertEquals(P2, body.path("paper").path("id").asText());
    assertEquals("S2-02 契约试卷乙（MinerU 初始）", body.path("paper").path("paper_title").asText());
    assertTrue(body.path("paper").path("standard_file_id").isNull());
    assertTrue(body.path("paper").path("source_url").isNull());
    assertTrue(body.path("formal_question").isNull());
    assertTrue(body.path("relation_id").isNull());
    assertTrue(body.path("source").path("page_range").isNull());
    assertEquals("MinerU 初始候选。", body.path("presentation").path("stem_text").asText());
    assertEquals("subjective", body.path("presentation").path("question_type").asText());
    assertEquals(0, body.path("presentation").path("options").size());
  }

  @Test
  void reviewContextReturnsFormalQuestionForProvisionalCandidate() throws Exception {
    JsonNode body =
        http.both(
            "/api/v1/question-candidates/" + C10 + "/review-context",
            IsolatedHttp.CREATOR,
            "user",
            200);
    assertEquals(C10, body.path("candidate").path("id").asText());
    assertEquals("approved", body.path("candidate").path("status").asText());
    assertEquals(Q6, body.path("formal_question").path("id").asText());
    assertEquals("provisional", body.path("formal_question").path("quality_status").asText());
    assertEquals(1, body.path("formal_question").path("version").asInt());
    assertEquals(R2, body.path("relation_id").asText());
  }

  @Test
  void reviewContextDeniesReprocessCandidateForUser() throws Exception {
    JsonNode body =
        http.both(
            "/api/v1/question-candidates/" + C3 + "/review-context",
            IsolatedHttp.CREATOR,
            "user",
            403);
    assertEquals("PERMISSION_DENIED", body.path("error").path("code").asText());
  }

  @Test
  void reviewContextDeniesForeignInitialCandidateForUser() throws Exception {
    JsonNode body =
        http.both(
            "/api/v1/question-candidates/" + C7 + "/review-context",
            IsolatedHttp.CREATOR,
            "user",
            403);
    assertEquals("PERMISSION_DENIED", body.path("error").path("code").asText());
  }

  @Test
  void reviewContextRejectsHistoricalCandidateForAdmin() throws Exception {
    JsonNode body =
        http.both(
            "/api/v1/question-candidates/" + C5 + "/review-context",
            IsolatedHttp.ADMIN,
            "admin",
            422);
    assertEquals("DRAFT_NOT_PUBLISHABLE", body.path("error").path("code").asText());
  }

  @Test
  void reviewContextRejectsCancelledCandidateForAdmin() throws Exception {
    JsonNode body =
        http.both(
            "/api/v1/question-candidates/" + C4 + "/review-context",
            IsolatedHttp.ADMIN,
            "admin",
            422);
    assertEquals("DRAFT_NOT_PUBLISHABLE", body.path("error").path("code").asText());
  }

  @Test
  void reviewContextMissingCandidateIs404() throws Exception {
    JsonNode body =
        http.both(
            "/api/v1/question-candidates/" + ABSENT + "/review-context",
            IsolatedHttp.CREATOR,
            "user",
            404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
  }

  @Test
  void duplicateCandidatesListedForSharedQuestion() throws Exception {
    JsonNode body =
        http.both(
            "/api/v1/questions/" + Q1 + "/duplicate-candidates", IsolatedHttp.CREATOR, "user", 200);
    assertEquals(1, body.path("items").size());
    JsonNode item = body.path("items").get(0);
    assertEquals(C9, item.path("id").asText());
    assertEquals(P3, item.path("paper_id").asText());
    assertEquals("S2-02 契约试卷丙（重处理）", item.path("paper_title").asText());
    assertEquals("11", item.path("question_no").asText());
    assertEquals("subjective", item.path("question_type").asText());
    assertEquals("11. 判为重复的候选。", item.path("stem_text").asText());
    assertEquals("duplicate", item.path("status").asText());
    assertEquals(0.93, item.path("duplicate_similarity").asDouble(), 0.00001);
    assertEquals(Q1, item.path("duplicate_evidence").path("matched_question_id").asText());
    assertTrue(item.path("created_at").asText().startsWith("2026-03-10T00:19:00"));
  }

  @Test
  void duplicateCandidatesEmptyForOtherQuestion() throws Exception {
    JsonNode body =
        http.both(
            "/api/v1/questions/" + Q2 + "/duplicate-candidates", IsolatedHttp.CREATOR, "user", 200);
    assertEquals(0, body.path("items").size());
    assertTrue(body.path("error").isMissingNode());
  }

  @Test
  void reviewReadsDoNotWriteCandidatesVectorsOrAudit() throws Exception {
    var db = new IsolatedPostgres();
    for (String path : READS) {
      var before = snapshot(db);
      try {
        assertEquals(
            200,
            http.request(IsolatedHttp.PYTHON, path, IsolatedHttp.CREATOR, "user").statusCode(),
            path);
      } finally {
        assertEquals(before, snapshot(db), "新连接读回 path=" + path);
      }
    }
    try (var connection = db.connect();
        var statement = connection.createStatement()) {
      try (var rows = statement.executeQuery("SELECT count(*) FROM question_candidates")) {
        assertTrue(rows.next());
        assertEquals(10, rows.getInt(1));
      }
      try (var rows = statement.executeQuery("SELECT count(*) FROM question_embeddings")) {
        assertTrue(rows.next());
        assertEquals(4, rows.getInt(1));
      }
      try (var rows = statement.executeQuery("SELECT count(*) FROM audit_events")) {
        assertTrue(rows.next());
        assertEquals(0, rows.getInt(1));
      }
    }
  }

  /** 提取 items 中的 id 列表。 */
  private List<String> ids(JsonNode value) {
    var ids = new ArrayList<String>();
    value.path("items").forEach(item -> ids.add(item.path("id").asText()));
    return ids;
  }

  /** 全表 JSONB 快照（新物理连接），用于证明读取路径零写入。 */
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
    return result;
  }
}
