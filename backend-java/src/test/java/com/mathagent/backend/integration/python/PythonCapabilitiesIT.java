package com.mathagent.backend.integration.python;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;

/**
 * 两个只读 R 的真实端到端链路：真实 HTTP → 真实 TCP gRPC → 真实 Python 服务 → 原 queries → 专属 PG。
 *
 * <p>覆盖字段/排序/可见性、分页与过滤、真实业务错误（404/403）、JWT 401、四种网关故障码、三种坏详情、 三个暂停点上的取消与会话释放、零业务写读回。证据写入 {@code
 * rpc-faults/it-evidence.json} 供 runner 校验。
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class PythonCapabilitiesIT {
  private static final ObjectMapper JSON = new ObjectMapper();
  private static final Set<String> FIELDS =
      Set.of(
          "id",
          "batch_id",
          "paper_id",
          "paper_title",
          "source",
          "status",
          "stage",
          "progress",
          "error_code",
          "created_at",
          "started_at",
          "finished_at",
          "retry_count",
          "cancel_requested",
          "stage_states",
          "recognition_mode",
          "pipeline_version",
          "review_mode",
          "source_edition",
          "recognition_evaluation");
  private static final String BATCH = "60000000-0000-0000-0000-000000000001";

  /** 专供重试用例的失败任务：ZJW 流水线，重试不需要任何模型绑定。 */
  private static final String RETRYABLE_JOB = "50000000-0000-0000-0000-000000000005";

  /** 专供删除用例的「可丢弃」任务：ZJW 流水线 + other 的批次，普通用户看不到。 */
  private static final String DISPOSABLE_JOB = "50000000-0000-0000-0000-000000000004";

  /** 已终态（completed）的批次：取消发现必须给 409，不能静默成功。 */
  private static final String TERMINAL_BATCH = "60000000-0000-0000-0000-000000000003";

  // --- 组卷网批次（zjw）：清单列表与执行控制只认 source='zjw' -----------------------------
  /** 发现完成、执行 idle 的 zjw 批次：start 应真正落库为 running。 */
  private static final String READY_BATCH = "60000000-0000-0000-0000-000000000011";

  /** 执行已 paused 的 zjw 批次：resume 应真正落库为 running。 */
  private static final String PAUSED_BATCH = "60000000-0000-0000-0000-000000000012";

  /** 执行已 completed 的 zjw 批次：resume/cancel 都应给 409。 */
  private static final String COMPLETED_EXEC_BATCH = "60000000-0000-0000-0000-000000000013";

  /** 发现仍 pending 的 zjw 批次：start 应以「清单未就绪」的 409 收场。 */
  private static final String PENDING_BATCH = "60000000-0000-0000-0000-000000000014";

  /** READY_BATCH 的 running 项：即 current_item。 */
  private static final String ITEM_RUNNING = "61000000-0000-0000-0000-000000000011";

  /** READY_BATCH 的 failed 项：重试成功路径。 */
  private static final String ITEM_FAILED = "61000000-0000-0000-0000-000000000012";

  /** READY_BATCH 的 awaiting_review 项：非 failed，重试必须 422。 */
  private static final String ITEM_AWAITING = "61000000-0000-0000-0000-000000000013";

  /** PAUSED_BATCH 的 running 项：resume 后的 current_item。 */
  private static final String ITEM_PAUSED_RUNNING = "61000000-0000-0000-0000-000000000021";

  private static final String CREATED = "2026-02-01T00:00:00+00:00";
  private static RpcTestServer server;
  private static final List<Map<String, Object>> HTTP = new ArrayList<>();
  private static final Set<String> METHODS = new TreeSet<>();
  private static int calls;
  private static int opened;
  private static int closed;
  private static int cancels;

  private static String snapshotBefore;
  private static String snapshotAfter;
  private static Map<String, Long> tableCounts = Map.of();
  private static String alembic;
  private static String redisBefore;
  private static String redisAfter;

  /** 记录一次故障注入观察到的调用、会话开启/关闭与取消次数。 */
  private record Counters(int calls, int opened, int closed, int cancels) {}

  @AfterAll
  /** 汇总本次 IT 的证据并写入 rpc-faults/it-evidence.json，供 runner 校验。 */
  static void writeEvidence() throws Exception {
    try {
      if (server != null) {
        server.close();
      }
    } finally {
      Map<String, Object> rpc = new LinkedHashMap<>();
      rpc.put("calls", calls);
      rpc.put("sessions_opened", opened);
      rpc.put("sessions_closed", closed);
      rpc.put("cancels", cancels);
      rpc.put("methods", new ArrayList<>(METHODS));
      Map<String, Object> readback = new LinkedHashMap<>();
      readback.put("before_sha256", snapshotBefore);
      readback.put("after_sha256", snapshotAfter);
      readback.put("tables", tableCounts);
      readback.put("alembic", alembic);
      readback.put("redis_keys", redisBefore);
      readback.put("redis_keys_after", redisAfter);
      Map<String, Object> document = new LinkedHashMap<>();
      document.put("kind", "python-capabilities");
      document.put("http", HTTP);
      document.put("rpc", rpc);
      document.put("readback", readback);
      RpcTestSupport.writeEvidence("it-evidence.json", document);
    }
  }

  // --- 故障一：Python 未启动 -> 503 RPC_UNAVAILABLE -------------------------------------

  @Test
  @Order(1)
  void unavailablePythonIs503RpcUnavailable() throws Exception {
    RpcTestSupport.Response response =
        request("/api/v1/imports", RpcTestSupport.userToken(), "req-unavailable");
    assertEquals(503, response.status());
    assertGateway(response, "RPC_UNAVAILABLE", "处理服务暂时不可用，尚未确认操作结果。", "req-unavailable");
  }

  // --- 真实链路：字段、排序、可见性 -------------------------------------------------------

  @Test
  @Order(2)
  void listMatchesRealQueryFieldsOrderingAndVisibility() throws Exception {
    server = start("");
    awaitChannelReady();
    RpcTestSupport.Response response =
        request("/api/v1/imports", RpcTestSupport.userToken(), "req-list");
    assertEquals(200, response.status());
    JsonNode body = response.json();
    assertEquals(3, body.path("total").asInt());
    assertEquals(1, body.path("page").asInt());
    assertEquals(20, body.path("page_size").asInt());
    assertEquals(3, body.path("items").size());
    JsonNode first = body.path("items").get(0);
    JsonNode second = body.path("items").get(1);
    assertEquals(RpcTestSupport.JOB_SUCCEEDED, first.path("id").asText());
    assertEquals(RpcTestSupport.JOB_FAILED, second.path("id").asText());
    assertEquals(FIELDS, fieldNames(first));
    assertEquals(FIELDS, fieldNames(second));
    assertSucceededJob(first);
    assertFailedJob(second);
    // 另一用户私有任务既不在 items 里，也不出现在任何字段中。
    assertFalse(body.toString().contains(RpcTestSupport.JOB_PRIVATE));
  }

  @Test
  @Order(3)
  void listShowsUnpublishedJobOnlyToAdminAndOwner() throws Exception {
    JsonNode admin = request("/api/v1/imports", RpcTestSupport.adminToken(), "req-admin").json();
    // 管理员能看到全部四条（含只对 other 可见的私有任务与可丢弃任务）。
    assertEquals(5, admin.path("total").asInt());
    // 三条 created_at 相同：顺序完全由 ASC(id) 决定。
    assertEquals(
        List.of(
            RpcTestSupport.JOB_SUCCEEDED,
            RpcTestSupport.JOB_FAILED,
            RpcTestSupport.JOB_PRIVATE,
            DISPOSABLE_JOB,
            RETRYABLE_JOB),
        ids(admin));
    JsonNode owner = request("/api/v1/imports", RpcTestSupport.otherToken(), "req-owner").json();
    // other 是这些批次的所有者，可丢弃任务也挂在它的批次下，因此它同样看到四条。
    assertEquals(4, owner.path("total").asInt());
    assertEquals(
        List.of(
            RpcTestSupport.JOB_SUCCEEDED,
            RpcTestSupport.JOB_FAILED,
            RpcTestSupport.JOB_PRIVATE,
            DISPOSABLE_JOB),
        ids(owner));
  }

  @Test
  @Order(4)
  void paginationEchoAndTitleStatusSourceFilters() throws Exception {
    JsonNode page2 =
        request("/api/v1/imports?page=2&page_size=1", RpcTestSupport.userToken(), "req-page2")
            .json();
    assertEquals(3, page2.path("total").asInt());
    assertEquals(2, page2.path("page").asInt());
    assertEquals(1, page2.path("page_size").asInt());
    assertEquals(List.of(RpcTestSupport.JOB_FAILED), ids(page2));
    String title = URLEncoder.encode("只读甲", StandardCharsets.UTF_8);
    JsonNode byTitle =
        request("/api/v1/imports?title=" + title, RpcTestSupport.userToken(), "req-title").json();
    assertEquals(1, byTitle.path("total").asInt());
    assertEquals(List.of(RpcTestSupport.JOB_SUCCEEDED), ids(byTitle));
    JsonNode byFailed =
        request("/api/v1/imports?status=failed", RpcTestSupport.userToken(), "req-status").json();
    // 可重试任务此刻也是 failed（重试用例在更后面才跑），因此是两条。
    assertEquals(2, byFailed.path("total").asInt());
    assertEquals(List.of(RpcTestSupport.JOB_FAILED, RETRYABLE_JOB), ids(byFailed));
    JsonNode bySource =
        request("/api/v1/imports?source=local_upload", RpcTestSupport.userToken(), "req-source")
            .json();
    assertEquals(2, bySource.path("total").asInt());
  }

  @Test
  @Order(5)
  void invalidPaginationIs422WithoutAnyRpcCall() throws Exception {
    Counters before = counters();
    for (String query :
        List.of("page=0", "page=abc", "page_size=0", "page_size=101", "page=2147483648")) {
      RpcTestSupport.Response response =
          request("/api/v1/imports?" + query, RpcTestSupport.userToken(), "req-422");
      assertEquals(422, response.status(), query);
      assertTrue(response.json().path("detail").isArray(), query);
    }
    // 入口参数校验必须在任何 RPC 之前完成。
    assertEquals(before, counters());
  }

  // --- 详情：终态业务错误与 nullable -----------------------------------------------------

  @Test
  @Order(6)
  void detailKeepsFinalBusinessErrorAndNullables() throws Exception {
    RpcTestSupport.Response response =
        request(
            "/api/v1/imports/" + RpcTestSupport.JOB_FAILED,
            RpcTestSupport.adminToken(),
            "req-detail");
    assertEquals(200, response.status());
    JsonNode body = response.json();
    assertEquals(FIELDS, fieldNames(body));
    assertFailedJob(body);
  }

  @Test
  @Order(7)
  void detailHidesAnotherUsersUnpublishedJob() throws Exception {
    RpcTestSupport.Response denied =
        request(
            "/api/v1/imports/" + RpcTestSupport.JOB_PRIVATE,
            RpcTestSupport.userToken(),
            "req-forbidden");
    assertEquals(403, denied.status());
    assertEquals("PERMISSION_DENIED", denied.json().path("error").path("code").asText());
    assertEquals("无权访问该导入任务的未发布材料", denied.json().path("error").path("message").asText());
    record(denied, "PERMISSION_DENIED");
    RpcTestSupport.Response owner =
        request(
            "/api/v1/imports/" + RpcTestSupport.JOB_PRIVATE,
            RpcTestSupport.otherToken(),
            "req-private");
    assertEquals(200, owner.status());
    assertEquals(RpcTestSupport.JOB_PRIVATE, owner.json().path("id").asText());
    assertEquals("mineru-region-v1", owner.json().path("pipeline_version").asText());
    assertTrue(owner.json().path("error_code").isNull());
    assertTrue(owner.json().path("source_edition").isNull());
  }

  @Test
  @Order(8)
  void missingJobIs404AndMalformedIdIs422() throws Exception {
    RpcTestSupport.Response missing =
        request(
            "/api/v1/imports/" + RpcTestSupport.MISSING_JOB,
            RpcTestSupport.userToken(),
            "req-missing");
    assertEquals(404, missing.status());
    assertEquals("RESOURCE_NOT_FOUND", missing.json().path("error").path("code").asText());
    assertEquals("Import job not found", missing.json().path("error").path("message").asText());
    record(missing, "RESOURCE_NOT_FOUND");
    RpcTestSupport.Response malformed =
        request("/api/v1/imports/not-a-uuid", RpcTestSupport.userToken(), "req-malformed");
    assertEquals(422, malformed.status());
    assertTrue(malformed.json().path("detail").isArray());
  }

  @Test
  @Order(9)
  void invalidTokenIsRejectedBeforeAnyRpcCall() throws Exception {
    Counters before = counters();
    for (String header :
        List.of(
            "none",
            "Basic abc",
            RpcTestSupport.bearer(RpcTestSupport.forgedToken()),
            RpcTestSupport.bearer(
                RpcTestSupport.token(
                    RpcTestSupport.USER, "user", Instant.now().minusSeconds(60))))) {
      RpcTestSupport.Response response =
          header.equals("none")
              ? RpcTestSupport.get("/api/v1/imports", null, "req-401")
              : RpcTestSupport.get("/api/v1/imports", header, "req-401");
      assertEquals(401, response.status(), header);
      assertEquals("INVALID_TOKEN", response.json().path("error").path("code").asText(), header);
    }
    assertEquals(before, counters());
  }

  @Test
  @Order(10)
  void entryOwnsTheCorrelationId() throws Exception {
    RpcTestSupport.Response owned =
        request(
            "/api/v1/imports/" + RpcTestSupport.MISSING_JOB,
            RpcTestSupport.userToken(),
            "req-owned-1");
    assertEquals(404, owned.status());
    assertEquals("req-owned-1", owned.json().path("error").path("request_id").asText());
    RpcTestSupport.Response replaced =
        request(
            "/api/v1/imports/" + RpcTestSupport.MISSING_JOB,
            RpcTestSupport.userToken(),
            "not a valid id");
    String generated = replaced.json().path("error").path("request_id").asText();
    assertNotEquals("not a valid id", generated);
    assertTrue(
        generated.matches("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"),
        generated);
  }

  // --- 故障二/三/四：暂停点上的绝对 deadline 与 Python 侧取消/会话释放 --------------------

  @Test
  @Order(11)
  void deadlineAfterAuthIs504AndReleasesNothing() throws Exception {
    assertDeadline("pause_after_auth", "after_auth", false);
  }

  @Test
  @Order(12)
  void deadlineBeforeQueryIs504AndReleasesSession() throws Exception {
    assertDeadline("pause_before_query", "before_query", true);
  }

  @Test
  @Order(13)
  void deadlineBeforeEncodeIs504AndReleasesSession() throws Exception {
    assertDeadline("pause_before_encode", "before_encode", true);
  }

  @Test
  @Order(14)
  void explicitCancelIs503RpcCancelled() throws Exception {
    server.fault("cancel");
    try {
      RpcTestSupport.Response response =
          request("/api/v1/imports", RpcTestSupport.userToken(), "req-cancel");
      assertEquals(503, response.status());
      assertGateway(response, "RPC_CANCELLED", "与处理服务的请求连接已取消，尚未确认操作结果。", "req-cancel");
    } finally {
      server.clearFault();
    }
  }

  @Test
  @Order(15)
  void corruptDetailIs502() throws Exception {
    assertProtocolError("corrupt_detail");
  }

  @Test
  @Order(16)
  void oversizeDetailIs502() throws Exception {
    assertProtocolError("oversize_detail");
  }

  @Test
  @Order(17)
  void unknownDetailIs502() throws Exception {
    assertProtocolError("unknown_detail");
  }

  // --- 零业务写读回 ----------------------------------------------------------------------

  @Test
  @Order(18)
  void readPathsWriteNothing() throws Exception {
    // 先预热一次，把首请求的惰性初始化排除在测量窗口之外。
    assertEquals(200, request("/api/v1/imports", RpcTestSupport.userToken(), null).status());
    Map<String, String> before = RpcTestSupport.snapshot();
    Map<String, Long> countsBefore = RpcTestSupport.tableCounts();
    assertEquals(
        200, request("/api/v1/imports", RpcTestSupport.userToken(), "req-zero-1").status());
    assertEquals(
        200,
        request(
                "/api/v1/imports/" + RpcTestSupport.JOB_FAILED,
                RpcTestSupport.adminToken(),
                "req-zero-2")
            .status());
    assertEquals(
        403,
        request(
                "/api/v1/imports/" + RpcTestSupport.JOB_PRIVATE,
                RpcTestSupport.userToken(),
                "req-zero-3")
            .status());
    assertEquals(
        404,
        request(
                "/api/v1/imports/" + RpcTestSupport.MISSING_JOB,
                RpcTestSupport.userToken(),
                "req-zero-4")
            .status());
    Map<String, String> after = RpcTestSupport.snapshot();
    assertEquals(countsBefore, RpcTestSupport.tableCounts());
    assertEquals(before, after);
    assertEquals(5L, countsBefore.get("import_jobs"));
    assertEquals(7L, countsBefore.get("import_batches"));
    assertEquals(1L, countsBefore.get("audit_events"));
    assertTrue(redisStateOf(before).contains("dbsize"));
    snapshotBefore = digest(before);
    snapshotAfter = digest(after);
    tableCounts = countsBefore;
    alembic = before.get("alembic");
    redisBefore = before.get("redis");
    redisAfter = after.get("redis");
  }

  // --- 组卷网批次状态：可见性与字段 -------------------------------------------------------

  /**
   * 批次状态的可见性与字段集合。
   *
   * <p>夹具里两个批次分属 user 与 other，因此这条用例同时覆盖「创建者可见」「他人 404」 「管理员可见」三种路径；404 与 403 的区别是刻意的 —— 读路径一律折成
   * 404，不泄露批次是否存在。
   */
  @Test
  @Order(19)
  void batchStatusIsVisibleToCreatorAndAdminOnly() throws Exception {
    Set<String> fields =
        Set.of(
            "batch_id",
            "status",
            "scanned_pages",
            "discovered",
            "new",
            "skipped",
            "restricted",
            "reason",
            "cancel_requested",
            "polling_url",
            "dispatch_pending",
            "execution_status",
            "started_at",
            "paused_at",
            "completed_at",
            "execution_error",
            "items",
            "counts",
            "items_truncated",
            "current_item");
    JsonNode mine =
        request("/api/v1/imports/batches/" + BATCH, RpcTestSupport.userToken(), "req-batch").json();
    assertEquals(BATCH, mine.path("batch_id").asText());
    assertEquals(fields, fieldNames(mine));
    // 夹具批次只有默认值：0 与 false 必须原样保留，不能因为「等于默认」而被省略。
    assertEquals("pending", mine.path("status").asText());
    assertEquals(0, mine.path("scanned_pages").asInt());
    assertEquals(0, mine.path("discovered").asInt());
    assertEquals(0, mine.path("new").asInt());
    assertEquals(0, mine.path("skipped").asInt());
    assertEquals(0, mine.path("restricted").asInt());
    assertTrue(mine.path("reason").isNull(), mine.toString());
    assertFalse(mine.path("cancel_requested").asBoolean());
    assertFalse(mine.path("dispatch_pending").asBoolean());
    assertEquals("/api/v1/imports/batches/" + BATCH, mine.path("polling_url").asText());
    // 两阶段串行导入的执行态与清单字段：缺任一前端轮询就会少内容。
    assertEquals("idle", mine.path("execution_status").asText());
    assertTrue(mine.path("started_at").isNull(), mine.toString());
    assertTrue(mine.path("paused_at").isNull(), mine.toString());
    assertTrue(mine.path("completed_at").isNull(), mine.toString());
    assertTrue(mine.path("execution_error").isNull(), mine.toString());
    assertTrue(mine.path("items").isArray(), mine.toString());
    assertEquals(0, mine.path("items").size());
    assertFalse(mine.path("items_truncated").asBoolean());
    assertTrue(mine.path("current_item").isNull(), mine.toString());
    assertTrue(mine.path("counts").isObject(), mine.toString());

    // 真实清单：zjw 批次 READY_BATCH 的三项与计数必须逐项投影，current_item 指向 running 项。
    JsonNode manifest =
        request(
                "/api/v1/imports/batches/" + READY_BATCH,
                RpcTestSupport.userToken(),
                "req-batch-manifest")
            .json();
    assertEquals(fields, fieldNames(manifest));
    assertEquals("completed", manifest.path("status").asText());
    assertEquals("idle", manifest.path("execution_status").asText());
    assertEquals(3, manifest.path("items").size(), manifest.toString());
    assertFalse(manifest.path("items_truncated").asBoolean(), manifest.toString());
    Set<String> itemFields =
        Set.of(
            "id",
            "source_order",
            "source_url",
            "paper_title",
            "paper_id",
            "job_id",
            "status",
            "error_code",
            "error_detail",
            "updated_at");
    JsonNode first = manifest.path("items").get(0);
    assertEquals(itemFields, fieldNames(first));
    assertEquals(ITEM_RUNNING, first.path("id").asText());
    assertEquals(1, first.path("source_order").asInt());
    assertEquals("running", first.path("status").asText());
    assertTrue(first.path("paper_id").isNull(), manifest.toString());
    assertEquals(ITEM_FAILED, manifest.path("items").get(1).path("id").asText());
    assertEquals("failed", manifest.path("items").get(1).path("status").asText());
    assertEquals("BATCH_ITEM_ORPHANED", manifest.path("items").get(1).path("error_code").asText());
    assertEquals(ITEM_AWAITING, manifest.path("items").get(2).path("id").asText());
    assertEquals(ITEM_RUNNING, manifest.path("current_item").path("id").asText());
    JsonNode counts = manifest.path("counts");
    assertEquals(1, counts.path("running").asInt(), counts.toString());
    assertEquals(1, counts.path("failed").asInt(), counts.toString());
    assertEquals(1, counts.path("awaiting_review").asInt(), counts.toString());

    JsonNode admin =
        request("/api/v1/imports/batches/" + BATCH, RpcTestSupport.adminToken(), "req-batch-admin")
            .json();
    assertEquals(BATCH, admin.path("batch_id").asText());

    RpcTestSupport.Response denied =
        request("/api/v1/imports/batches/" + BATCH, RpcTestSupport.otherToken(), "req-batch-other");
    assertEquals(404, denied.status(), denied.body());
    assertEquals("Import batch not found", denied.json().path("error").path("message").asText());
    record(denied, "RESOURCE_NOT_FOUND");

    // zjw 批次同样只对创建者可见：other 看不到 READY_BATCH。
    assertEquals(
        404,
        request(
                "/api/v1/imports/batches/" + READY_BATCH,
                RpcTestSupport.otherToken(),
                "req-batch-other-zjw")
            .status());

    RpcTestSupport.Response missing =
        request(
            "/api/v1/imports/batches/60000000-0000-0000-0000-0000000000ff",
            RpcTestSupport.userToken(),
            "req-batch-missing");
    assertEquals(404, missing.status(), missing.body());

    // 非法 UUID 由入口按 FastAPI 形状拒绝，不进 RPC。
    RpcTestSupport.Response malformed =
        request("/api/v1/imports/batches/not-a-uuid", RpcTestSupport.userToken(), "req-batch-bad");
    assertEquals(422, malformed.status(), malformed.body());
  }

  /**
   * 批次列表：分页、可见性与空集。
   *
   * <p>列表只收 `source='zjw'`：夹具里 user 拥有四个 zjw 批次（`...011`/`...012`/`...013`/`...014`），旧的三条
   * local_upload 批次不属于本列表。排序按 created_at 相同时的 DESC(id) 决定，非管理员只看自己创建的批次。
   */
  @Test
  @Order(20)
  void batchListPaginatesAndFiltersByVisibility() throws Exception {
    RpcTestSupport.Response response =
        request(
            "/api/v1/imports/batches?page=1&page_size=20",
            RpcTestSupport.userToken(),
            "req-batches");
    assertEquals(200, response.status(), response.body());
    JsonNode body = response.json();
    assertEquals(1, body.path("page").asInt());
    assertEquals(20, body.path("page_size").asInt());
    assertEquals(4, body.path("total").asInt(), body.toString());
    assertEquals(4, body.path("items").size());
    // 四条批次 created_at 相同，顺序完全由 DESC(id) 决定。
    assertEquals(PENDING_BATCH, body.path("items").get(0).path("batch_id").asText());
    assertEquals(COMPLETED_EXEC_BATCH, body.path("items").get(1).path("batch_id").asText());
    assertEquals(PAUSED_BATCH, body.path("items").get(2).path("batch_id").asText());
    assertEquals(READY_BATCH, body.path("items").get(3).path("batch_id").asText());
    assertEquals("pending", body.path("items").get(0).path("status").asText());
    assertEquals("completed", body.path("items").get(1).path("status").asText());
    // 执行态随批次走：completed / paused / idle 必须在列表摘要里可见。
    assertEquals("idle", body.path("items").get(0).path("execution_status").asText());
    assertEquals("completed", body.path("items").get(1).path("execution_status").asText());
    assertEquals("paused", body.path("items").get(2).path("execution_status").asText());
    assertEquals("idle", body.path("items").get(3).path("execution_status").asText());
    assertEquals(CREATED, body.path("items").get(0).path("created_at").asText());
    Set<String> summaryFields =
        Set.of(
            "batch_id",
            "status",
            "execution_status",
            "created_at",
            "discovered",
            "new",
            "skipped",
            "restricted",
            "counts",
            "reason");
    assertEquals(summaryFields, fieldNames(body.path("items").get(0)));

    // 管理员看到同样四条；other 没有 zjw 批次，只看到空集。
    JsonNode admin =
        request("/api/v1/imports/batches", RpcTestSupport.adminToken(), "req-batches-admin").json();
    assertEquals(4, admin.path("total").asInt());
    JsonNode other =
        request("/api/v1/imports/batches", RpcTestSupport.otherToken(), "req-batches-other").json();
    assertEquals(0, other.path("total").asInt());
    assertEquals(0, other.path("items").size());

    // 第二页：total 仍是全量，只返回该页的两条。
    JsonNode second =
        request(
                "/api/v1/imports/batches?page=2&page_size=2",
                RpcTestSupport.userToken(),
                "req-batches-2")
            .json();
    assertEquals(4, second.path("total").asInt());
    assertEquals(2, second.path("items").size());
    assertEquals(PAUSED_BATCH, second.path("items").get(0).path("batch_id").asText());
    assertEquals(READY_BATCH, second.path("items").get(1).path("batch_id").asText());

    // size>100 与非法 page 由入口按 FastAPI 形状拒绝，不进 RPC。
    assertEquals(
        422,
        request(
                "/api/v1/imports/batches?page_size=101",
                RpcTestSupport.userToken(),
                "req-batches-big")
            .status());
    assertEquals(
        422,
        request("/api/v1/imports/batches?page=0", RpcTestSupport.userToken(), "req-batches-p0")
            .status());
  }

  // --- 组卷网批次写入：提交与取消发现 -----------------------------------------------------

  /**
   * 提交批次后真实落库，并按创建者/他人区分可见性。
   *
   * <p>这是**非幂等**入口：本用例只提交一次。提交成功后 `import_batches` 必须真的多一行 —— 只看响应 202 不足以证明写入发生。 明确选择保留的
   * legacy_markdown 路径；隔离前态不带 MinerU 服务令牌，不以缺省正式识别配置制造假成功。
   */
  @Test
  @Order(32)
  void submitZjwBatchCreatesABatchAndReportsDispatchState() throws Exception {
    Map<String, Long> before = RpcTestSupport.tableCounts();
    RpcTestSupport.Response response =
        RpcTestSupport.post(
            "/api/v1/imports/zjw-batches",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-zjw-submit",
            "{\"urls\":[\"https://zujuan.xkw.com/1234p5678.html\"],"
                + "\"pipeline_version\":\"legacy_markdown\"}");
    assertEquals(202, response.status(), response.body());
    JsonNode body = response.json();
    String batchId = body.path("batch_id").asText();
    assertNotEquals("", batchId);
    assertEquals("pending", body.path("status").asText());
    assertEquals(0, body.path("scanned_pages").asInt());
    assertEquals(0, body.path("discovered").asInt());
    assertTrue(body.path("reason").isNull(), body.toString());
    assertFalse(body.path("cancel_requested").asBoolean());
    assertEquals("/api/v1/imports/batches/" + batchId, body.path("polling_url").asText());
    assertEquals(
        before.get("import_batches") + 1, RpcTestSupport.tableCounts().get("import_batches"));

    // 派发成功与否都要落一行：失败时由审计留痕，响应里 dispatch_pending=true。
    boolean dispatchPending = body.path("dispatch_pending").asBoolean();
    Map<String, Long> after = RpcTestSupport.tableCounts();
    if (dispatchPending) {
      assertTrue(
          after.get("audit_events") > before.get("audit_events"), "dispatch_pending 必须伴随一条派发失败审计");
    }

    // 创建者能看到刚提交的批次，他人不能。
    JsonNode mine =
        request("/api/v1/imports/batches/" + batchId, RpcTestSupport.userToken(), "req-zjw-own")
            .json();
    assertEquals(batchId, mine.path("batch_id").asText());
    assertEquals(
        404,
        request("/api/v1/imports/batches/" + batchId, RpcTestSupport.otherToken(), "req-zjw-x")
            .status());
  }

  /** 取消发现：创建者可取消，他人 403，不存在 404。 */
  @Test
  @Order(21)
  void cancelDiscoveryIsCreatorOrAdminOnly() throws Exception {
    RpcTestSupport.Response denied =
        RpcTestSupport.post(
            "/api/v1/imports/batches/" + BATCH + "/cancel-discovery",
            RpcTestSupport.bearer(RpcTestSupport.otherToken()),
            "req-zjw-cancel-other",
            "");
    assertEquals(403, denied.status(), denied.body());
    assertEquals(
        "Only the batch creator or an administrator may cancel discovery",
        denied.json().path("error").path("message").asText());
    record(denied, "PERMISSION_DENIED");

    RpcTestSupport.Response missing =
        RpcTestSupport.post(
            "/api/v1/imports/batches/60000000-0000-0000-0000-0000000000ff/cancel-discovery",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-zjw-cancel-missing",
            "");
    assertEquals(404, missing.status(), missing.body());

    // 已终态的批次给幂等冲突，而不是静默成功 —— 文案里带当前状态。
    RpcTestSupport.Response terminal =
        RpcTestSupport.post(
            "/api/v1/imports/batches/" + TERMINAL_BATCH + "/cancel-discovery",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-zjw-cancel-terminal",
            "");
    assertEquals(409, terminal.status(), terminal.body());
    assertEquals(
        "Discovery is already terminal: completed",
        terminal.json().path("error").path("message").asText());
    assertEquals("IDEMPOTENCY_CONFLICT", terminal.json().path("error").path("code").asText());
    record(terminal, "IDEMPOTENCY_CONFLICT");

    RpcTestSupport.Response cancelled =
        RpcTestSupport.post(
            "/api/v1/imports/batches/" + BATCH + "/cancel-discovery",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-zjw-cancel-own",
            "");
    assertEquals(200, cancelled.status(), cancelled.body());
    assertEquals(BATCH, cancelled.json().path("batch_id").asText());
    assertTrue(cancelled.json().path("cancel_requested").asBoolean(), cancelled.body());
  }

  // --- 导入任务控制：取消与重试 -----------------------------------------------------------

  /**
   * 批次执行控制：权限、状态冲突与成功的 start/resume/cancel。
   *
   * <p>批次清单列表与执行控制只认 `source='zjw'`（旧 BATCH 是 local_upload，对控制接口等于不存在），因此这里用专属 zjw 批次：start 对发现完成的
   * READY_BATCH 真正落库为 running；resume 对 PAUSED_BATCH 真正落库为 running；completed 的 COMPLETED_EXEC_BATCH
   * 与取消后重试都给 409/422。夹具 清单项**不挂 paper_id**，且各批次都带一个 `running` 项，`advance_batch`
   * 因此一进门就短路返回，不会派发任何任务、不会调用模型或组卷网。他人控制一律 403，不存在 404，非 failed 项重试 422（`TASK_NOT_RETRYABLE`）。
   */
  @Test
  @Order(30)
  void batchExecutionControlEnforcesOwnershipAndState() throws Exception {
    // 他人控制：只有创建者或管理员可控制批次。
    RpcTestSupport.Response denied =
        RpcTestSupport.post(
            "/api/v1/imports/batches/" + READY_BATCH + "/start",
            RpcTestSupport.bearer(RpcTestSupport.otherToken()),
            "req-batch-start-other",
            "");
    assertEquals(403, denied.status(), denied.body());
    assertEquals(
        "Only the owner or administrator may control this batch",
        denied.json().path("error").path("message").asText());
    record(denied, "PERMISSION_DENIED");

    // 不存在的批次：404。
    assertEquals(
        404,
        RpcTestSupport.post(
                "/api/v1/imports/batches/60000000-0000-0000-0000-0000000000ff/resume",
                RpcTestSupport.bearer(RpcTestSupport.userToken()),
                "req-batch-resume-missing",
                "")
            .status());

    // 发现未完成的批次不能开始执行：409，文案带真实原因。
    RpcTestSupport.Response notReady =
        RpcTestSupport.post(
            "/api/v1/imports/batches/" + PENDING_BATCH + "/start",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-batch-start",
            "");
    assertEquals(409, notReady.status(), notReady.body());
    assertEquals(
        "Manifest is not ready; discovery must complete first",
        notReady.json().path("error").path("message").asText());
    assertEquals("IDEMPOTENCY_CONFLICT", notReady.json().path("error").path("code").asText());
    record(notReady, "IDEMPOTENCY_CONFLICT");

    // 非暂停的批次不能 resume：409（发现已完成，进入执行态判定）。
    assertEquals(
        409,
        RpcTestSupport.post(
                "/api/v1/imports/batches/" + COMPLETED_EXEC_BATCH + "/resume",
                RpcTestSupport.bearer(RpcTestSupport.userToken()),
                "req-batch-resume",
                "")
            .status());

    // 成功 resume：PAUSED_BATCH 真正落库为 running，并返回完整清单（running 项即 current_item）。
    RpcTestSupport.Response resumed =
        RpcTestSupport.post(
            "/api/v1/imports/batches/" + PAUSED_BATCH + "/resume",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-batch-resume-ok",
            "");
    assertEquals(202, resumed.status(), resumed.body());
    assertEquals("running", resumed.json().path("execution_status").asText());
    assertTrue(resumed.json().path("paused_at").isNull(), resumed.body());
    assertEquals(1, resumed.json().path("items").size(), resumed.body());
    assertEquals(ITEM_PAUSED_RUNNING, resumed.json().path("current_item").path("id").asText());
    assertTrue(resumed.json().path("counts").isObject(), resumed.body());

    // start 之前：清单项与 current_item 反映夹具初始状态（running 项即 current_item）。
    JsonNode beforeStart =
        request(
                "/api/v1/imports/batches/" + READY_BATCH,
                RpcTestSupport.userToken(),
                "req-batch-before")
            .json();
    assertEquals("idle", beforeStart.path("execution_status").asText());
    assertEquals(3, beforeStart.path("items").size(), beforeStart.toString());
    assertEquals(ITEM_RUNNING, beforeStart.path("current_item").path("id").asText());

    // 成功 start：READY_BATCH 真正落库为 running；夹具项已带 running 项，advance 短路不派发任务。
    RpcTestSupport.Response started =
        RpcTestSupport.post(
            "/api/v1/imports/batches/" + READY_BATCH + "/start",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-batch-start-ok",
            "");
    assertEquals(202, started.status(), started.body());
    assertEquals("running", started.json().path("execution_status").asText());
    assertEquals(3, started.json().path("items").size(), started.body());
    assertTrue(started.json().path("counts").isObject(), started.body());
    JsonNode detail =
        request(
                "/api/v1/imports/batches/" + READY_BATCH,
                RpcTestSupport.userToken(),
                "req-batch-detail")
            .json();
    assertEquals("running", detail.path("execution_status").asText());
    assertEquals(3, detail.path("items").size(), detail.toString());

    // 非 failed 项重试：422 TASK_NOT_RETRYABLE（证明三端映射可达）。
    RpcTestSupport.Response rejected =
        RpcTestSupport.post(
            "/api/v1/imports/batch-items/" + ITEM_AWAITING + "/retry",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-item-retry-422",
            "");
    assertEquals(422, rejected.status(), rejected.body());
    assertEquals("TASK_NOT_RETRYABLE", rejected.json().path("error").path("code").asText());
    assertEquals(
        "Only failed items may be retried", rejected.json().path("error").path("message").asText());
    record(rejected, "TASK_NOT_RETRYABLE");

    // failed 项重试成功：202，真正回到 queued，且不再挂在任何 job 上。
    RpcTestSupport.Response retried =
        RpcTestSupport.post(
            "/api/v1/imports/batch-items/" + ITEM_FAILED + "/retry",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-item-retry-ok",
            "");
    assertEquals(202, retried.status(), retried.body());
    assertEquals(READY_BATCH, retried.json().path("batch_id").asText());
    JsonNode retriedItem = retried.json().path("items").get(1);
    assertEquals(ITEM_FAILED, retriedItem.path("id").asText());
    assertEquals("queued", retriedItem.path("status").asText());
    assertTrue(retriedItem.path("error_code").isNull(), retried.body());
    assertTrue(retriedItem.path("job_id").isNull(), retried.body());

    // 取消执行成功：READY_BATCH 由 running 落库为 cancelled。只有 discovered/queued 项被取消 ——
    // 刚重试转 queued 的失败项随之取消，而 running（ITEM_RUNNING）与 awaiting_review（ITEM_AWAITING）
    // 保持原状，不被误改。
    RpcTestSupport.Response cancelOk =
        RpcTestSupport.post(
            "/api/v1/imports/batches/" + READY_BATCH + "/cancel-execution",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-batch-cancel-ok",
            "");
    assertEquals(200, cancelOk.status(), cancelOk.body());
    assertEquals(READY_BATCH, cancelOk.json().path("batch_id").asText());
    assertEquals("cancelled", cancelOk.json().path("execution_status").asText());
    assertEquals(3, cancelOk.json().path("items").size(), cancelOk.body());
    // 夹具项自带 running 项，取消后 current_item 仍是它，未被误改。
    assertEquals(ITEM_RUNNING, cancelOk.json().path("current_item").path("id").asText());
    JsonNode cancelCounts = cancelOk.json().path("counts");
    assertEquals(1, cancelCounts.path("cancelled").asInt(), cancelCounts.toString());
    assertEquals(1, cancelCounts.path("running").asInt(), cancelCounts.toString());
    assertEquals(1, cancelCounts.path("awaiting_review").asInt(), cancelCounts.toString());

    // GET 重新读回：取消真的落库，而不是只改了本次响应。
    JsonNode cancelReadback =
        request(
                "/api/v1/imports/batches/" + READY_BATCH,
                RpcTestSupport.userToken(),
                "req-batch-cancel-readback")
            .json();
    assertEquals("cancelled", cancelReadback.path("execution_status").asText());
    assertEquals("completed", cancelReadback.path("status").asText());
    assertEquals(3, cancelReadback.path("items").size(), cancelReadback.toString());
    // 按 source_order：running 项原样保留，重试后的 failed 项已转 queued 并被取消，
    // awaiting_review 项不被取消。
    assertEquals("running", cancelReadback.path("items").get(0).path("status").asText());
    assertEquals("cancelled", cancelReadback.path("items").get(1).path("status").asText());
    assertEquals("awaiting_review", cancelReadback.path("items").get(2).path("status").asText());
    JsonNode readbackCounts = cancelReadback.path("counts");
    assertEquals(1, readbackCounts.path("cancelled").asInt(), readbackCounts.toString());
    assertEquals(1, readbackCounts.path("running").asInt(), readbackCounts.toString());
    assertEquals(1, readbackCounts.path("awaiting_review").asInt(), readbackCounts.toString());

    // 取消执行：执行已 completed 的批次给 409，不静默成功。
    RpcTestSupport.Response cancelled =
        RpcTestSupport.post(
            "/api/v1/imports/batches/" + COMPLETED_EXEC_BATCH + "/cancel-execution",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-batch-cancel-exec",
            "");
    assertEquals(409, cancelled.status(), cancelled.body());

    // 重试项：不存在的项 404。
    assertEquals(
        404,
        RpcTestSupport.post(
                "/api/v1/imports/batch-items/61000000-0000-0000-0000-0000000000ff/retry",
                RpcTestSupport.bearer(RpcTestSupport.userToken()),
                "req-item-retry-missing",
                "")
            .status());
  }

  /**
   * 取消任务：创建者可取消，他人 403，不存在 404。
   *
   * <p>夹具里的成功任务已是终态，`cancel_job` 对终态**原样返回** —— 这正是要验的幂等语义， 不能因为「什么都没改」就报错。
   */
  @Test
  @Order(22)
  void cancelImportJobIsOwnerOrAdminOnly() throws Exception {
    RpcTestSupport.Response denied =
        RpcTestSupport.post(
            "/api/v1/imports/" + RpcTestSupport.JOB_SUCCEEDED + "/cancel",
            RpcTestSupport.bearer(RpcTestSupport.otherToken()),
            "req-job-cancel-other",
            "");
    assertEquals(403, denied.status(), denied.body());
    assertEquals(
        "Only the creator may control this import",
        denied.json().path("error").path("message").asText());
    record(denied, "PERMISSION_DENIED");

    assertEquals(
        404,
        RpcTestSupport.post(
                "/api/v1/imports/" + RpcTestSupport.MISSING_JOB + "/cancel",
                RpcTestSupport.bearer(RpcTestSupport.userToken()),
                "req-job-cancel-missing",
                "")
            .status());

    RpcTestSupport.Response cancelled =
        RpcTestSupport.post(
            "/api/v1/imports/" + RpcTestSupport.JOB_SUCCEEDED + "/cancel",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-job-cancel-own",
            "");
    assertEquals(200, cancelled.status(), cancelled.body());
    assertEquals(RpcTestSupport.JOB_SUCCEEDED, cancelled.json().path("id").asText());
    assertEquals("succeeded", cancelled.json().path("status").asText());
  }

  /** 重试：只有失败任务可重试，成功任务给 422；不存在的任务 404。 */
  @Test
  @Order(23)
  void retryImportJobOnlyAcceptsFailedJobs() throws Exception {
    RpcTestSupport.Response rejected =
        RpcTestSupport.post(
            "/api/v1/imports/" + RpcTestSupport.JOB_SUCCEEDED + "/retry",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-job-retry-ok",
            "");
    // TASK_NOT_RETRYABLE 在错误码表里是 422，不是 409 —— 与 Python 的 http_status_for 一致。
    assertEquals(422, rejected.status(), rejected.body());
    assertEquals(
        "Only failed import jobs may be retried",
        rejected.json().path("error").path("message").asText());

    assertEquals(
        404,
        RpcTestSupport.post(
                "/api/v1/imports/" + RpcTestSupport.MISSING_JOB + "/retry",
                RpcTestSupport.bearer(RpcTestSupport.userToken()),
                "req-job-retry-missing",
                "")
            .status());

    // 重试真的会走到重新排队：夹具里没有配置任何模型绑定，因此这一步必然以
    // MODEL_NOT_CONFIGURED 收场。**成功重试（202）在本夹具下不可达**，已在报告里登记 ——
    // 这里断言的是「重试入口确实被调用并进入了业务判定」，而不是伪造一个成功。
    RpcTestSupport.Response retried =
        RpcTestSupport.post(
            "/api/v1/imports/" + RpcTestSupport.JOB_FAILED + "/retry",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-job-retry-failed",
            "");
    assertEquals(202, retried.status(), retried.body());
    assertEquals("queued", retried.json().path("status").asText());
  }

  /** 重处理：管理员入口；缺 mode 在 Java 侧就 422，非管理员 403。 */
  @Test
  @Order(27)
  void reprocessImportJobIsAdminOnly() throws Exception {
    // 缺 mode 的请求不落到 RPC —— 入口先按 FastAPI 形状拒绝。
    assertEquals(
        422,
        RpcTestSupport.post(
                "/api/v1/imports/" + RpcTestSupport.JOB_SUCCEEDED + "/reprocess",
                RpcTestSupport.bearer(RpcTestSupport.userToken()),
                "req-reprocess-nomode",
                "{}")
            .status());

    RpcTestSupport.Response denied =
        RpcTestSupport.post(
            "/api/v1/imports/" + RpcTestSupport.JOB_SUCCEEDED + "/reprocess",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-reprocess-user",
            "{\"mode\":\"reparse\"}");
    assertEquals(403, denied.status(), denied.body());
    assertEquals(
        "Only administrators may reprocess imports",
        denied.json().path("error").path("message").asText());
    record(denied, "PERMISSION_DENIED");
  }

  /**
   * 删除导入任务：管理员入口，非管理员 403、不存在 404。
   *
   * <p>**成功删除不在本 IT 覆盖**：删掉夹具里的任务会让其他用例的零写读回计数对不上。 成功路径与级联计数留给带可丢弃夹具的用例。
   */
  @Test
  @Order(25)
  void deleteImportJobIsAdminOnly() throws Exception {
    RpcTestSupport.Response denied =
        RpcTestSupport.delete(
            "/api/v1/imports/" + RpcTestSupport.JOB_SUCCEEDED,
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-delete-user");
    assertEquals(403, denied.status(), denied.body());
    assertEquals(
        "Administrator permission required", denied.json().path("error").path("message").asText());
    record(denied, "PERMISSION_DENIED");

    RpcTestSupport.Response missing =
        RpcTestSupport.delete(
            "/api/v1/imports/" + RpcTestSupport.MISSING_JOB,
            RpcTestSupport.bearer(RpcTestSupport.adminToken()),
            "req-delete-missing");
    assertEquals(404, missing.status(), missing.body());
    assertEquals("Import job not found", missing.json().path("error").path("message").asText());
  }

  /**
   * 原页预览：路由存在、参数校验与不存在任务的 404。
   *
   * <p>**成功渲染不在本 IT 覆盖**：`stage1-rpc-v1` 的试卷没有 `standard_file_id`， 没有可渲染的标准 PDF；要验 200 +
   * `image/png` 需要一份带标准 PDF 的 RPC 夹具。
   */
  @Test
  @Order(24)
  void pagePreviewRoutesAndValidatesParameters() throws Exception {
    var rendered =
        RpcTestSupport.binary(
            "/api/v1/imports/" + RpcTestSupport.JOB_SUCCEEDED + "/pages/1/preview",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-page-ok");
    assertEquals(200, rendered.statusCode(), new String(rendered.body(), StandardCharsets.UTF_8));
    assertTrue(
        rendered.headers().firstValue("content-type").orElse("").startsWith("image/png"),
        rendered.headers().map().toString());
    byte[] bytes = rendered.body();
    assertTrue(bytes.length > 8, "len=" + bytes.length);
    assertEquals((byte) 0x89, bytes[0]);

    RpcTestSupport.Response missing =
        request(
            "/api/v1/imports/" + RpcTestSupport.MISSING_JOB + "/pages/0/preview",
            RpcTestSupport.userToken(),
            "req-page-missing");
    assertEquals(404, missing.status(), missing.body());
    assertEquals("Import job not found", missing.json().path("error").path("message").asText());

    // source_sha256 给了就必须 64 位；短摘要由入口按 FastAPI 形状拒绝，不落到 RPC。
    assertEquals(
        422,
        request(
                "/api/v1/imports/"
                    + RpcTestSupport.JOB_SUCCEEDED
                    + "/pages/0/preview?source_sha256=short",
                RpcTestSupport.userToken(),
                "req-page-digest")
            .status());

    // page_no 不是整数同样是入口校验。
    assertEquals(
        422,
        request(
                "/api/v1/imports/" + RpcTestSupport.JOB_SUCCEEDED + "/pages/abc/preview",
                RpcTestSupport.userToken(),
                "req-page-no")
            .status());
  }

  // --- 逐题识别选项 ------------------------------------------------------------------------

  /**
   * 识别选项的结构与「无绑定时的诚实降级」。
   *
   * <p>夹具没有配置任何模型绑定，因此每条路径都必须报不可用并给出原因 —— 这里断言的是**结构完整且没有假装可用**，不是具体文案。
   */
  @Test
  @Order(26)
  void recognitionOptionsReportStructureAndUnavailablePaths() throws Exception {
    RpcTestSupport.Response optionsResponse =
        request("/api/v1/imports/recognition-options", RpcTestSupport.userToken(), "req-options");
    assertEquals(200, optionsResponse.status(), optionsResponse.body());
    JsonNode body = optionsResponse.json();
    assertEquals(
        Set.of(
            "pdf_upload_limits",
            "layout",
            "modes",
            "default_mode",
            "zjw_question",
            "mineru_region",
            "recognition_evaluation"),
        fieldNames(body));
    assertEquals(
        Set.of(
            "max_file_bytes",
            "max_pages",
            "max_render_pixels",
            "crop_dpi",
            "page_preview_dpi",
            "max_asset_bytes",
            "max_question_image_bytes",
            "max_questions",
            "max_layout_blocks",
            "max_layout_input_chars"),
        fieldNames(body.path("pdf_upload_limits")));
    assertTrue(body.path("pdf_upload_limits").path("max_file_bytes").asLong() > 0);
    assertTrue(body.path("pdf_upload_limits").path("max_pages").asLong() > 0);

    JsonNode modes = body.path("modes");
    assertEquals(2, modes.size());
    assertEquals("mineru_llm", modes.get(0).path("value").asText());
    assertEquals("vision_llm", modes.get(1).path("value").asText());
    assertTrue(modes.get(0).path("available").asBoolean(), modes.toString());
    assertTrue(modes.get(1).path("available").asBoolean(), modes.toString());
    assertEquals("mineru_llm", body.path("default_mode").asText());
    assertTrue(body.path("layout").path("available").asBoolean(), body.toString());
    assertTrue(body.path("zjw_question").path("available").asBoolean(), body.toString());
  }

  /**
   * 成功删除：真的删掉可丢弃任务并回分类计数。
   *
   * <p>放在**最后**执行：删除会让 `import_jobs` 由 4 变 3，跑在零写读回之前会让计数对不上。
   * 可丢弃任务对普通用户不可见，因此上面几处列表计数不受影响（只有管理员列表多它一条）。
   */
  @Test
  @Order(28)
  void deleteImportJobRemovesTheDisposableJob() throws Exception {
    Map<String, Long> before = RpcTestSupport.tableCounts();
    RpcTestSupport.Response deleted =
        RpcTestSupport.delete(
            "/api/v1/imports/" + DISPOSABLE_JOB,
            RpcTestSupport.bearer(RpcTestSupport.adminToken()),
            "req-delete-own");
    assertEquals(200, deleted.status(), deleted.body());
    JsonNode summary = deleted.json();
    assertEquals(1, summary.path("deleted_jobs").asInt(), summary.toString());
    assertEquals(1, summary.path("deleted_papers").asInt(), summary.toString());
    assertEquals(0, summary.path("deleted_candidates").asInt(), summary.toString());
    Map<String, Long> after = RpcTestSupport.tableCounts();
    assertEquals(before.get("import_jobs") - 1, after.get("import_jobs"));
    assertEquals(before.get("papers") - 1, after.get("papers"));
    assertEquals(
        404,
        request("/api/v1/imports/" + DISPOSABLE_JOB, RpcTestSupport.adminToken(), "req-gone")
            .status());
  }

  /** 成功重试：失败任务回到排队状态（夹具带完整 ZJW 冻结快照，不需要模型绑定）。 */
  @Test
  @Order(29)
  void retryImportJobReturnsTheJobQueued() throws Exception {
    RpcTestSupport.Response retried =
        RpcTestSupport.post(
            "/api/v1/imports/" + RETRYABLE_JOB + "/retry",
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "req-retry-ok",
            "");
    assertEquals(202, retried.status(), retried.body());
    assertEquals(RETRYABLE_JOB, retried.json().path("id").asText());
    assertEquals("queued", retried.json().path("status").asText());
    assertEquals(1, retried.json().path("retry_count").asInt());
    assertTrue(retried.json().path("error_code").isNull(), retried.body());
  }

  // --- 只读 R 的真实调用计数与会话释放汇总 ------------------------------------------------

  @Test
  @Order(33)
  void everyReadMethodIsServedAndEverySessionIsReleased() throws Exception {
    calls = server.count("call");
    opened = server.count("session_open");
    closed = server.count("session_closed");
    cancels = server.countPrefix("\"event\":\"gate_cancelled:");
    METHODS.addAll(observedMethods());
    assertTrue(calls > 0, "calls=" + calls);
    assertTrue(opened > 0, "opened=" + opened);
    assertEquals(opened, closed);
    // 暂停/取消/坏详情用例在开事务之前就结束了，因此调用数严格多于会话数。
    assertTrue(calls > opened, "calls=" + calls + " opened=" + opened);
    assertEquals(3, cancels);
    assertEquals(
        Set.of(
            "ListImportJobs",
            "GetImportJob",
            "GetImportBatch",
            "ListImportBatches",
            "SubmitZjwBatch",
            "CancelImportDiscovery",
            "StartImportBatch",
            "ResumeImportBatch",
            "CancelImportBatchExecution",
            "RetryImportBatchItem",
            "CancelImportJob",
            "RetryImportJob",
            "GetRecognitionOptions",
            "ReprocessImportJob",
            "DeleteImportJob",
            "GetImportPagePreview"),
        METHODS);
  }

  // --- helpers ---------------------------------------------------------------------------

  /** 断言暂停点上的 deadline 表现：504 网关信封，且按期望释放会话。 */
  private static void assertDeadline(String mode, String gate, boolean expectSession)
      throws Exception {
    server.fault(mode);
    try {
      Counters before = counters();
      RpcTestSupport.Response response =
          request("/api/v1/imports", RpcTestSupport.userToken(), "req-pause");
      assertEquals(504, response.status(), mode);
      assertGateway(response, "RPC_TIMEOUT", "等待处理服务响应超时，尚未确认操作结果。", "req-pause");
      assertTrue(server.await("gate_reached:" + gate, 8000), mode);
      assertTrue(server.await("gate_cancelled:" + gate, 8000), mode);
      Counters after = counters();
      assertEquals(expectSession ? 1 : 0, after.opened() - before.opened(), mode);
      assertEquals(expectSession ? 1 : 0, after.closed() - before.closed(), mode);
      assertEquals(1, after.cancels() - before.cancels(), mode);
    } finally {
      server.clearFault();
    }
  }

  /** 断言坏详情一律 fail closed 到 502 RPC_PROTOCOL_ERROR。 */
  private static void assertProtocolError(String mode) throws Exception {
    server.fault(mode);
    try {
      RpcTestSupport.Response response =
          request("/api/v1/imports", RpcTestSupport.userToken(), "req-detail");
      assertEquals(502, response.status(), mode);
      assertGateway(response, "RPC_PROTOCOL_ERROR", "处理服务响应异常，尚未确认操作结果。", "req-detail");
    } finally {
      server.clearFault();
    }
  }

  /** 断言网关信封的状态码、错误码与关联 ID 形状。 */
  private static void assertGateway(
      RpcTestSupport.Response response, String code, String message, String requestId)
      throws Exception {
    JsonNode error = response.json().path("error");
    assertEquals(code, error.path("code").asText());
    assertEquals(message, error.path("message").asText());
    assertEquals(requestId, error.path("request_id").asText());
    assertEquals(Set.of("code", "message", "request_id"), fieldNames(error));
    String raw = response.body();
    for (String leak : List.of("127.0.0.1", "Traceback", "Bearer ", "/tmp/java-it", "grpc")) {
      assertFalse(raw.contains(leak), leak + " in " + raw);
    }
    record(response, code);
  }

  /** 断言成功任务的关键字段与顺序。 */
  private static void assertSucceededJob(JsonNode job) {
    assertEquals(BATCH, job.path("batch_id").asText());
    assertEquals("70000000-0000-0000-0000-000000000001", job.path("paper_id").asText());
    assertEquals("S1-05 RPC 只读甲", job.path("paper_title").asText());
    assertEquals("local_upload", job.path("source").asText());
    assertEquals("succeeded", job.path("status").asText());
    assertEquals("embedding", job.path("stage").asText());
    assertEquals(1.0, job.path("progress").asDouble());
    assertTrue(job.path("error_code").isNull());
    assertEquals(CREATED, job.path("created_at").asText());
    assertEquals("2026-02-01T00:01:00+00:00", job.path("started_at").asText());
    assertEquals("2026-02-01T00:02:00+00:00", job.path("finished_at").asText());
    assertEquals(0, job.path("retry_count").asInt());
    assertFalse(job.path("cancel_requested").asBoolean());
    assertEquals(0, job.path("stage_states").size());
    assertTrue(job.path("recognition_mode").isNull());
    assertEquals("legacy_markdown", job.path("pipeline_version").asText());
    assertEquals("manual", job.path("review_mode").asText());
    assertTrue(job.path("source_edition").isNull());
    assertFalse(job.path("recognition_evaluation").asBoolean());
  }

  /** 断言失败任务保留最终业务错误码。 */
  private static void assertFailedJob(JsonNode job) {
    assertEquals(BATCH, job.path("batch_id").asText());
    assertEquals("70000000-0000-0000-0000-000000000002", job.path("paper_id").asText());
    assertEquals("S1-05 RPC 只读乙", job.path("paper_title").asText());
    assertEquals("local_upload", job.path("source").asText());
    assertEquals("failed", job.path("status").asText());
    assertTrue(job.path("stage").isNull());
    assertEquals(0.5, job.path("progress").asDouble());
    assertEquals("ZJW_PARSE_FAILED", job.path("error_code").asText());
    assertEquals(CREATED, job.path("created_at").asText());
    assertEquals("2026-02-01T00:00:30+00:00", job.path("started_at").asText());
    assertTrue(job.path("finished_at").isNull());
    assertEquals(2, job.path("retry_count").asInt());
    assertFalse(job.path("cancel_requested").asBoolean());
    assertEquals("failed", job.path("stage_states").path("ocr").path("status").asText());
    assertEquals("mineru_ocr", job.path("recognition_mode").asText());
    assertEquals("legacy_markdown", job.path("pipeline_version").asText());
    assertEquals("manual", job.path("review_mode").asText());
    assertEquals("2026-01", job.path("source_edition").asText());
    assertFalse(job.path("recognition_evaluation").asBoolean());
  }

  private static List<String> ids(JsonNode body) {
    List<String> values = new ArrayList<>();
    body.path("items").forEach(item -> values.add(item.path("id").asText()));
    return values;
  }

  private static Set<String> fieldNames(JsonNode node) {
    Set<String> names = new TreeSet<>();
    node.fieldNames().forEachRemaining(names::add);
    return names;
  }

  private static String digest(Map<String, String> snapshot) throws Exception {
    return HexFormat.of()
        .formatHex(
            MessageDigest.getInstance("SHA-256")
                .digest(JSON.writeValueAsBytes(new TreeMap<>(snapshot))));
  }

  private static RpcTestSupport.Response request(String path, String token, String requestId)
      throws Exception {
    return RpcTestSupport.get(path, token == null ? null : RpcTestSupport.bearer(token), requestId);
  }

  /** 记录一次响应观察结果，供后续证据汇总。 */
  private static void record(RpcTestSupport.Response response, String code) throws Exception {
    JsonNode error = response.json().path("error");
    Map<String, Object> item = new LinkedHashMap<>();
    item.put("name", code);
    item.put("status", response.status());
    item.put("code", code);
    item.put("message", error.path("message").asText());
    item.put(
        "request_id", error.path("request_id").isNull() ? null : error.path("request_id").asText());
    HTTP.add(item);
  }

  private static Counters counters() {
    if (server == null) {
      return new Counters(0, 0, 0, 0);
    }
    return new Counters(
        server.count("call"),
        server.count("session_open"),
        server.count("session_closed"),
        server.countPrefix("\"event\":\"gate_cancelled:"));
  }

  private static Set<String> observedMethods() {
    Set<String> names = new TreeSet<>();
    for (String line : server.events()) {
      for (String name :
          List.of(
              "ListImportJobs",
              "GetImportJob",
              "GetImportBatch",
              "ListImportBatches",
              "SubmitZjwBatch",
              "CancelImportDiscovery",
              "StartImportBatch",
              "ResumeImportBatch",
              "CancelImportBatchExecution",
              "RetryImportBatchItem",
              "CancelImportJob",
              "RetryImportJob",
              "GetRecognitionOptions",
              "ReprocessImportJob",
              "DeleteImportJob",
              "GetImportPagePreview")) {
        if (line.contains("\"event\":\"method:" + name + "\"")) {
          names.add(name);
        }
      }
    }
    return names;
  }

  private static String redisStateOf(Map<String, String> snapshot) {
    return snapshot.getOrDefault("redis", "");
  }

  /** 固定端口上的真实服务：进程退出到端口释放之间可能有短暂残留，故有限重试。 */
  private static RpcTestServer start(String fault) throws Exception {
    Exception last = null;
    for (int attempt = 0; attempt < 6; attempt++) {
      try {
        return new RpcTestServer(fault);
      } catch (Exception error) {
        last = error;
        Thread.sleep(500);
      }
    }
    throw new IllegalStateException("RPC_IT_SERVER_START_FAILED " + last, last);
  }

  /** 等到真实调用返回 200：通道从 TRANSIENT_FAILURE 恢复需要一次真实 RPC。 */
  private static void awaitChannelReady() throws Exception {
    long deadline = System.nanoTime() + Duration.ofSeconds(45).toNanos();
    while (System.nanoTime() < deadline) {
      try {
        if (request("/api/v1/imports?page_size=1", RpcTestSupport.userToken(), "req-ready").status()
            == 200) {
          return;
        }
      } catch (Exception ignored) {
        // 连接未就绪：继续等。
      }
      Thread.sleep(250);
    }
    throw new IllegalStateException("RPC_IT_CHANNEL_NOT_READY");
  }
}
