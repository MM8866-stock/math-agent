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
