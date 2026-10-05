package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.mathagent.backend.support.IsolatedHttp;
import org.junit.jupiter.api.Test;

/**
 * J3-2b 模型用量任务明细的隔离契约，夹具 {@code stage2-models-v1}。
 *
 * <p>时间窗固定用 {@code all}：夹具里的调用时间戳是写死的（2026-09-10 起）， 用 {@code today} / {@code 7d}
 * 会让断言随执行日期时红时绿。{@code all} 取最早一条记录的当天零点， 因此结果与运行时刻无关。
 *
 * <p>每个用例都先经 {@link IsolatedHttp#both} 让 Python 参考与 Java 候选给出同一份 JSON， 再做逐字段断言 —— 两侧同形才算契约一致，光看
 * Java 自己算对不算数。
 */
class ModelUsageIT {
  private static final String TASKS = "/api/v1/settings/model-usage/tasks";

  private static final String SUMMARY = "/api/v1/settings/model-usage/summary";

  /** 甲名下第一份试卷对应的导入任务，标题走 {@code source_title}。 */
  private static final String TASK_A = "5e000000-0000-0000-0000-000000000201";

  /** 第二份试卷对应的导入任务，{@code source_title} 为空，标题回退到 {@code paper_title}。 */
  private static final String TASK_B = "5e000000-0000-0000-0000-000000000202";

  /** 已被删除的任务：{@code import_jobs} 里没有这一行，但调用记录仍在。 */
  private static final String TASK_GONE = "5e000000-0000-0000-0000-000000000301";

  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void tasksAreAggregatedPerTaskInRecentOrder() throws Exception {
    JsonNode body = http.both(TASKS + "?window=all", IsolatedHttp.ADMIN, "admin", 200);
    assertEquals("all", body.path("window").asText());
    assertFalse(body.path("include_tests").asBoolean());
    assertEquals("recent", body.path("sort").asText());
    assertEquals(1, body.path("page").asInt());
    assertEquals(20, body.path("page_size").asInt());
    // 三组：任务 A、任务 B、以及那条任务已删除的调用。
    assertEquals(3, body.path("total").asInt());
    assertEquals(3, body.path("items").size());

    // recent 按最后一次调用倒序：已删除任务(09-12) > B(09-11) > A(09-10)。
    JsonNode gone = body.path("items").get(0);
    JsonNode taskB = body.path("items").get(1);
    JsonNode taskA = body.path("items").get(2);
    assertEquals(TASK_GONE, gone.path("task_id").asText());
    assertEquals(TASK_B, taskB.path("task_id").asText());
    assertEquals(TASK_A, taskA.path("task_id").asText());

    // A：一次成功 + 一次失败。失败那条没有任何用量，因此计入 unknown_usage_calls。
    assertEquals(2, taskA.path("calls").asInt());
    assertEquals(1, taskA.path("failed_calls").asInt());
    assertEquals(1, taskA.path("unknown_usage_calls").asInt());
    assertEquals(100, taskA.path("input_tokens").asInt());
    assertEquals(50, taskA.path("output_tokens").asInt());
    assertEquals(150, taskA.path("total_tokens").asInt());
    assertEquals(700, taskA.path("cost_micros").asInt());
    assertEquals("succeeded", taskA.path("status").asText());
    assertTrue(taskA.path("task_exists").asBoolean());
    assertEquals("2026-09-10T00:00:00+00:00", taskA.path("first_call_at").asText());
    assertEquals("2026-09-10T01:00:00+00:00", taskA.path("last_call_at").asText());

    // B：全部未定价 —— cost_micros 必须留空，不能补成 0，否则界面会显示「0 元」而不是「未定价」。
    assertEquals(1, taskB.path("calls").asInt());
    assertEquals(0, taskB.path("failed_calls").asInt());
    assertEquals(0, taskB.path("unknown_usage_calls").asInt());
    assertEquals(300, taskB.path("total_tokens").asInt());
    assertTrue(taskB.path("cost_micros").isNull(), taskB.toString());
  }

  @Test
  void titlesFallBackFromSourceTitleToPaperTitleThenFixedText() throws Exception {
    JsonNode items =
        http.both(TASKS + "?window=all", IsolatedHttp.ADMIN, "admin", 200).path("items");
    // 三级回退：来源标题优先，其次试卷标题，都没有才用固定文案。
    assertEquals("组卷网·来源标题", items.get(2).path("title").asText());
    assertEquals("夹具试卷·标题回退", items.get(1).path("title").asText());
    JsonNode gone = items.get(0);
    assertEquals("已删除的任务", gone.path("title").asText());
    assertFalse(gone.path("task_exists").asBoolean());
    // 任务没了，状态也就是空的；界面据此区分「已删除」与「失败」。
    assertTrue(gone.path("status").isNull(), gone.toString());
  }

  @Test
  void diagnosticOperationsAreExcludedUnlessTheyAreConnectionTests() throws Exception {
    JsonNode plain = http.both(TASKS + "?window=all", IsolatedHttp.ADMIN, "admin", 200);
    // 默认排除全部诊断操作：A 上的 models 调用与 B 上的 provider_test 都不计入。
    assertEquals(150, plain.path("items").get(2).path("total_tokens").asInt());
    assertEquals(1, plain.path("items").get(1).path("calls").asInt());

    JsonNode withTests =
        http.both(TASKS + "?window=all&include_tests=true", IsolatedHttp.ADMIN, "admin", 200);
    assertTrue(withTests.path("include_tests").asBoolean());
    // 勾选后只额外纳入两个连接测试：B 多出一条 provider_test。
    JsonNode taskB = withTests.path("items").get(1);
    assertEquals(2, taskB.path("calls").asInt());
    assertEquals(207, taskB.path("input_tokens").asInt());
    assertEquals(107, taskB.path("output_tokens").asInt());
    assertEquals(314, taskB.path("total_tokens").asInt());
    assertEquals(2, taskB.path("cost_micros").asInt());
    assertEquals("2026-09-11T01:00:00+00:00", taskB.path("last_call_at").asText());
    // models 不在「测试」之列，勾选也不会被纳入。
    assertEquals(150, withTests.path("items").get(2).path("total_tokens").asInt());
  }

  @Test
  void sortsByTokensAndCostWithNullsLast() throws Exception {
    JsonNode tokens =
        http.both(TASKS + "?window=all&sort=tokens", IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(TASK_B, tokens.path("items").get(0).path("task_id").asText());
    assertEquals(TASK_A, tokens.path("items").get(1).path("task_id").asText());
    assertEquals(TASK_GONE, tokens.path("items").get(2).path("task_id").asText());

    // 费用排序把未定价的任务排在最后，而不是当成 0 元排到中间。
    JsonNode cost = http.both(TASKS + "?window=all&sort=cost", IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(TASK_A, cost.path("items").get(0).path("task_id").asText());
    assertEquals(TASK_GONE, cost.path("items").get(1).path("task_id").asText());
    assertEquals(TASK_B, cost.path("items").get(2).path("task_id").asText());
  }

  @Test
  void paginationKeepsTheTotalButSlicesTheItems() throws Exception {
    JsonNode second =
        http.both(TASKS + "?window=all&page=2&page_size=1", IsolatedHttp.ADMIN, "admin", 200);
    // total 是整窗计数，不随分页缩小 —— 前端据此渲染页码。
    assertEquals(3, second.path("total").asInt());
    assertEquals(2, second.path("page").asInt());
    assertEquals(1, second.path("page_size").asInt());
    assertEquals(1, second.path("items").size());
    assertEquals(TASK_B, second.path("items").get(0).path("task_id").asText());

    JsonNode beyond =
        http.both(TASKS + "?window=all&page=9&page_size=20", IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(3, beyond.path("total").asInt());
    assertEquals(0, beyond.path("items").size());
  }

  @Test
  void invalidQueryParametersAreRejectedAsPydanticValidation() throws Exception {
    assertRejected(TASKS + "?window=year", "window", "literal_error");
    assertRejected(TASKS + "?sort=size", "sort", "literal_error");
    assertRejected(TASKS + "?page=0", "page", "greater_than_equal");
    assertRejected(TASKS + "?page_size=101", "page_size", "less_than_equal");
    assertRejected(TASKS + "?page=abc", "page", "int_parsing");
    assertRejected(TASKS + "?include_tests=maybe", "include_tests", "bool_parsing");
  }

  @Test
  void nonAdminIsDenied() throws Exception {
    var response =
        http.request(IsolatedHttp.JAVA, TASKS + "?window=all", IsolatedHttp.CREATOR, "user");
    assertEquals(403, response.statusCode(), response.body());
    assertTrue(response.body().contains("PERMISSION_DENIED"), response.body());
  }

  @Test
  void summaryAggregatesEveryProductionCallInTheWindow() throws Exception {
    JsonNode body = summaryBoth(SUMMARY + "?window=all");
    assertEquals("all", body.path("window").asText());
    assertFalse(body.path("include_tests").asBoolean());
    // 起点是全部调用里最早一条所在北京自然日的 00:00 —— **不按 task_id 过滤**，
    // 因此三条没有任务的历史调用把起点拉到 09-05，而不是用量行的 09-10。
    assertEquals("2026-09-05T00:00:00+08:00", body.path("window_start").asText());
    assertEquals("day", body.path("series_granularity").asText());

    // 汇总不要求调用挂在任务上：三条无任务的调用同样计入。
    JsonNode summary = body.path("summary");
    assertEquals(7, summary.path("calls").asInt());
    assertEquals(1, summary.path("failed_calls").asInt());
    // 三条历史调用没有 token_usage，加上那次失败的重试，共 4 条。
    assertEquals(4, summary.path("unknown_usage_calls").asInt());
    // 未定价 = 费用为空且输入输出都已知：两条历史调用加一条用量调用。
    assertEquals(3, summary.path("unpriced_calls").asInt());
    assertEquals(3320, summary.path("input_tokens").asInt());
    assertEquals(670, summary.path("output_tokens").asInt());
    // total_tokens 走 token_usage 而不是输入加输出，两者不等正是这条断言的用处。
    assertEquals(470, summary.path("total_tokens").asInt());
    assertEquals(1704, summary.path("cost_micros").asInt());
    // 无任务的调用不进任务计数。
    assertEquals(3, summary.path("task_count").asInt());
  }

  @Test
  void summaryGroupsByPurposeAndByModel() throws Exception {
    JsonNode body = summaryBoth(SUMMARY + "?window=all");
    JsonNode purposes = body.path("by_purpose");
    assertEquals(1, purposes.size());
    assertEquals("question_split", purposes.get(0).path("purpose").asText());
    assertEquals(7, purposes.get(0).path("calls").asInt());
    assertEquals(1704, purposes.get(0).path("cost_micros").asInt());

    // 按 token 总量倒序：用量模型在前，历史模型在后。
    JsonNode models = body.path("by_model");
    assertEquals(2, models.size());
    JsonNode usage = models.get(0);
    assertEquals("gpt-fixture-usage", usage.path("model").asText());
    // 这个模型名在夹具里没有对应的模型条目，因此没有行 id、也没有单价。
    assertTrue(usage.path("provider_model_id").isNull(), usage.toString());
    assertEquals("对齐样本-甲", usage.path("provider_name").asText());
    assertEquals(4, usage.path("calls").asInt());
    assertEquals(470, usage.path("total_tokens").asInt());
    assertTrue(usage.path("input_price").isNull(), usage.toString());

    JsonNode legacy = models.get(1);
    assertEquals("gpt-fixture-4o", legacy.path("model").asText());
    assertEquals("5b000000-0000-0000-0000-000000000001", legacy.path("provider_model_id").asText());
    assertEquals(3, legacy.path("calls").asInt());
    assertEquals(0, legacy.path("total_tokens").asInt());
    assertEquals(999, legacy.path("cost_micros").asInt());
    assertEquals(2, legacy.path("unpriced_calls").asInt());
  }

  @Test
  void summaryFillsEmptyBucketsWithoutGaps() throws Exception {
    JsonNode body = summaryBoth(SUMMARY + "?window=all");
    JsonNode series = body.path("series");
    // 起点那天就是第一个桶，中间没有调用的日子也要补 0，否则趋势图会断开。
    assertEquals("2026-09-05", series.get(0).path("bucket").asText());
    assertEquals(3, series.get(0).path("calls").asInt());
    assertEquals(3010, series.get(0).path("input_tokens").asInt());
    assertEquals(999, series.get(0).path("cost_micros").asInt());
    JsonNode day10 = bucket(series, "2026-09-10");
    assertEquals(2, day10.path("calls").asInt());
    assertEquals(100, day10.path("input_tokens").asInt());
    assertEquals(700, day10.path("cost_micros").asInt());
    JsonNode day6 = bucket(series, "2026-09-06");
    assertEquals(0, day6.path("calls").asInt());
    assertEquals(0, day6.path("cost_micros").asInt());
    // 09-11 只有一条未定价调用：那天确实有调用，但花了多少还不知道 —— 留空而不是 0。
    JsonNode day11 = bucket(series, "2026-09-11");
    assertEquals(1, day11.path("calls").asInt());
    assertTrue(day11.path("cost_micros").isNull(), day11.toString());
    // 最后一个桶是「今天」（北京时区），跨度随运行日期变化，所以只断言它在场且连续。
    assertEquals(shanghaiToday(), series.get(series.size() - 1).path("bucket").asText());
    assertTrue(series.size() > 20, "series=" + series.size());
  }

  @Test
  void summaryWindowEndIsShanghaiOffsetAndNearNow() throws Exception {
    // window_end 是「当前时刻」，两端必然差几微秒，因此上面用归一化比较；
    // 这里单独把它的形状与时区钉死，免得归一化把真问题一起抹掉。
    var response =
        http.request(IsolatedHttp.JAVA, SUMMARY + "?window=all", IsolatedHttp.ADMIN, "admin");
    assertEquals(200, response.statusCode(), response.body());
    String end =
        new com.fasterxml.jackson.databind.ObjectMapper()
            .readTree(response.body())
            .path("window_end")
            .asText();
    assertTrue(end.matches("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(\\.\\d{6})?\\+08:00"), end);
    var moment = java.time.OffsetDateTime.parse(end).toInstant();
    assertTrue(
        Math.abs(java.time.Duration.between(moment, java.time.Instant.now()).toSeconds()) < 120,
        end);
  }

  @Test
  void taskDetailListsPurposesAndCallsInOrder() throws Exception {
    JsonNode body =
        http.both(TASKS + "/" + TASK_A + "?include_tests=false", IsolatedHttp.ADMIN, "admin", 200);
    JsonNode task = body.path("task");
    assertEquals(TASK_A, task.path("task_id").asText());
    assertEquals("组卷网·来源标题", task.path("title").asText());
    assertTrue(task.path("task_exists").asBoolean());
    assertEquals(2, task.path("calls").asInt());
    assertEquals(1, task.path("failed_calls").asInt());
    assertEquals(1, task.path("unknown_usage_calls").asInt());
    assertEquals(150, task.path("total_tokens").asInt());
    assertEquals(700, task.path("cost_micros").asInt());
    assertFalse(body.path("truncated").asBoolean());

    JsonNode purposes = body.path("by_purpose");
    assertEquals(1, purposes.size());
    assertEquals("question_split", purposes.get(0).path("purpose").asText());
    assertEquals(2, purposes.get(0).path("calls").asInt());

    JsonNode calls = body.path("calls");
    assertEquals(2, calls.size());
    JsonNode first = calls.get(0);
    assertEquals("5e000000-0000-0000-0000-000000000401", first.path("attempt_id").asText());
    assertEquals("2026-09-10T00:00:00+00:00", first.path("created_at").asText());
    assertEquals("question_split", first.path("purpose").asText());
    assertEquals("gpt-fixture-usage", first.path("model").asText());
    assertEquals("succeeded", first.path("status").asText());
    assertEquals(1, first.path("attempt").asInt());
    assertEquals(1, first.path("duration_ms").asInt());
    assertEquals(150, first.path("total_tokens").asInt());
    assertEquals(700, first.path("cost_micros").asInt());
    assertTrue(first.path("fallback_reason").isNull(), first.toString());

    // 第二条与第一条共用逻辑调用，因此是同一逻辑调用的第 2 次尝试。
    JsonNode retry = calls.get(1);
    assertEquals("5e000000-0000-0000-0000-000000000401", retry.path("logical_call_id").asText());
    assertEquals(2, retry.path("attempt").asInt());
    assertEquals("other", retry.path("status").asText());
    assertTrue(retry.path("input_tokens").isNull(), retry.toString());
    assertTrue(retry.path("total_tokens").isNull(), retry.toString());
    assertTrue(retry.path("cost_micros").isNull(), retry.toString());
  }

  @Test
  void taskDetailMapsUnknownStatusToOther() throws Exception {
    // 夹具里的失败调用状态是 failed —— 不在网关状态表里，必须收敛成 other 而不是原样透出。
    JsonNode calls =
        http.both(TASKS + "/" + TASK_A, IsolatedHttp.ADMIN, "admin", 200).path("calls");
    assertEquals("other", calls.get(1).path("status").asText());
  }

  @Test
  void taskDetailOfUnknownTaskIsZeroedNotNotFound() throws Exception {
    // Python 不判任务存在性：查不到就给一份全零的汇总，任务删除后历史用量仍可查。
    JsonNode body =
        http.both(
            TASKS + "/00000000-0000-0000-0000-0000000000ff", IsolatedHttp.ADMIN, "admin", 200);
    JsonNode task = body.path("task");
    assertEquals("00000000-0000-0000-0000-0000000000ff", task.path("task_id").asText());
    assertFalse(task.path("task_exists").asBoolean());
    assertTrue(task.path("status").isNull(), task.toString());
    assertEquals(0, task.path("calls").asInt());
    assertTrue(task.path("cost_micros").isNull(), task.toString());
    assertTrue(task.path("first_call_at").isNull(), task.toString());
    assertEquals(0, body.path("calls").size());
    assertEquals(0, body.path("by_purpose").size());
    assertFalse(body.path("truncated").asBoolean());
  }

  @Test
  void taskDetailRejectsMalformedIdsAndWindows() throws Exception {
    var badId = http.request(IsolatedHttp.JAVA, TASKS + "/not-a-uuid", IsolatedHttp.ADMIN, "admin");
    assertEquals(422, badId.statusCode(), badId.body());
    JsonNode detail =
        new com.fasterxml.jackson.databind.ObjectMapper()
            .readTree(badId.body())
            .path("detail")
            .get(0);
    assertEquals("uuid_parsing", detail.path("type").asText());
    assertEquals("task_id", detail.path("loc").get(1).asText());

    assertRejected(SUMMARY + "?window=year", "window", "literal_error");
    assertRejected(SUMMARY + "?include_tests=maybe", "include_tests", "bool_parsing");
  }

  @Test
  void summaryAndDetailDenyNonAdmins() throws Exception {
    for (String path : new String[] {SUMMARY, TASKS + "/" + TASK_A}) {
      var response = http.request(IsolatedHttp.JAVA, path, IsolatedHttp.CREATOR, "user");
      assertEquals(403, response.statusCode(), path);
      assertTrue(response.body().contains("PERMISSION_DENIED"), response.body());
    }
  }

  /** 汇总响应里的 window_end 是「当前时刻」，比较前归一化掉。 */
  private JsonNode summaryBoth(String path) throws Exception {
    return http.bothNormalized(
        path,
        IsolatedHttp.ADMIN,
        "admin",
        200,
        node -> {
          ((com.fasterxml.jackson.databind.node.ObjectNode) node).put("window_end", "<now>");
          return node;
        });
  }

  /** 趋势里取某个日期的桶。 */
  private static JsonNode bucket(JsonNode series, String label) {
    for (JsonNode item : series) {
      if (label.equals(item.path("bucket").asText())) return item;
    }
    throw new AssertionError("missing bucket " + label);
  }

  /** 北京时区的今天，格式与趋势标签一致。 */
  private static String shanghaiToday() {
    return java.time.ZonedDateTime.now(java.time.ZoneId.of("Asia/Shanghai"))
        .format(java.time.format.DateTimeFormatter.ofPattern("uuuu-MM-dd"));
  }

  /** 断言一条查询参数被 Pydantic 风格地拒绝：422，且明细里的 type 与 loc 都对得上。 */
  private void assertRejected(String path, String field, String type) throws Exception {
    var response = http.request(IsolatedHttp.JAVA, path, IsolatedHttp.ADMIN, "admin");
    assertEquals(422, response.statusCode(), path);
    JsonNode detail =
        new com.fasterxml.jackson.databind.ObjectMapper()
            .readTree(response.body())
            .path("detail")
            .get(0);
    assertEquals(type, detail.path("type").asText(), path);
    assertEquals("query", detail.path("loc").get(0).asText(), path);
    assertEquals(field, detail.path("loc").get(1).asText(), path);
  }
}
