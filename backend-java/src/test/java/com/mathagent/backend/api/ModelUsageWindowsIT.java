package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.support.IsolatedHttp;
import com.mathagent.backend.support.IsolatedPostgres;
import java.sql.Connection;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.ZoneId;
import java.time.ZonedDateTime;
import java.time.format.DateTimeFormatter;
import org.junit.jupiter.api.Test;

/**
 * J3-2 相对窗口与按月分桶的隔离契约，夹具 {@code stage3-usage-windows-v1}。
 *
 * <p>既有 {@link ModelUsageIT} 一律用 {@code all}：夹具时间戳写死，相对窗口会随执行日期时红时绿。本类补齐 {@code today}/{@code
 * 7d}/{@code 30d} 与跨 60 天的按月分桶 —— 夹具在 seed 时冻结一个上海日期锚点， 调用按「锚点 + N 天」落点，覆盖今天/1/6/7/29/30/65/90 天边界。
 *
 * <p>锚点从库里冻结的批次行读回（{@link #anchorDay()}），**不在每个用例里重算午夜**：seed 与探针若各自取 「今天」，跨零点就会漂移。{@code
 * window_end} 是「当前时刻」，与 Python 参考比对前先归一化，另有一条 用例单独把它的形状、时区与「接近现在」钉死。
 *
 * <p>每个用例都先经 {@link IsolatedHttp#both} / {@code bothNormalized} 让 Python 参考与 Java 候选给出同一份
 * JSON，再做逐字段断言 —— 两侧同形才算契约一致。
 */
class ModelUsageWindowsIT {
  private static final String TASKS = "/api/v1/settings/model-usage/tasks";

  private static final String SUMMARY = "/api/v1/settings/model-usage/summary";

  /** 夹具的批次行 id：锚点就冻结在它的 {@code created_at} 上。 */
  private static final String BATCH = "6f000000-0000-0000-0000-000000000001";

  /** 今天那笔生产调用的任务（来源标题优先）。 */
  private static final String TASK_TODAY = "6f000000-0000-0000-0000-000000000201";

  /** 历史调用的任务（来源标题为空，标题回退到试卷标题）。 */
  private static final String TASK_OLD = "6f000000-0000-0000-0000-000000000202";

  private static final ZoneId SHANGHAI = ZoneId.of("Asia/Shanghai");

  private final IsolatedHttp http = new IsolatedHttp();

  private final ObjectMapper mapper = new ObjectMapper();

  @Test
  void todayWindowSeesOnlyTodaysProductionCall() throws Exception {
    LocalDate anchor = anchorDay();
    JsonNode body = summaryBoth(SUMMARY + "?window=today");
    assertEquals("today", body.path("window").asText());
    assertEquals("day", body.path("series_granularity").asText());
    // 今天：唯一一笔生产调用（另一笔 models 是诊断，任何窗口都不计入）。
    assertEquals(1, body.path("summary").path("calls").asInt());
    assertEquals(1000, body.path("summary").path("input_tokens").asInt());
    assertEquals(500, body.path("summary").path("output_tokens").asInt());
    assertEquals(1500, body.path("summary").path("total_tokens").asInt());
    assertEquals(3000, body.path("summary").path("cost_micros").asInt());
    assertEquals(1, body.path("summary").path("task_count").asInt());
    // 起点是锚点当天 00:00（+08:00），不是一个空窗。
    assertEquals(shanghaiMidnight(anchor), body.path("window_start").asText());
    assertEquals(1, body.path("series").size());
    assertEquals(
        anchor.format(DateTimeFormatter.ofPattern("uuuu-MM-dd")),
        body.path("series").get(0).path("bucket").asText());
    assertEquals(1, body.path("series").get(0).path("calls").asInt());
    assertEquals(3000, body.path("series").get(0).path("cost_micros").asInt());
  }

  @Test
  void sevenDayWindowCoversSixDaysBackAndExcludesDaySeven() throws Exception {
    LocalDate anchor = anchorDay();
    JsonNode body = summaryBoth(SUMMARY + "?window=7d");
    assertEquals("day", body.path("series_granularity").asText());
    // 今天 + 1 天（重试对）+ 6 天（连接测试被排除）＝ 3 笔生产调用；第 7 天那笔在窗外。
    JsonNode summary = body.path("summary");
    assertEquals(3, summary.path("calls").asInt());
    assertEquals(1, summary.path("failed_calls").asInt());
    assertEquals(1, summary.path("unknown_usage_calls").asInt());
    assertEquals(1, summary.path("unpriced_calls").asInt());
    assertEquals(1200, summary.path("input_tokens").asInt());
    assertEquals(600, summary.path("output_tokens").asInt());
    assertEquals(1800, summary.path("total_tokens").asInt());
    assertEquals(3000, summary.path("cost_micros").asInt());
    assertEquals(2, summary.path("task_count").asInt());
    assertEquals(shanghaiMidnight(anchor.minusDays(6)), body.path("window_start").asText());
    assertEquals(7, body.path("series").size());
    assertEquals(
        (anchor.minusDays(6)).format(DateTimeFormatter.ofPattern("uuuu-MM-dd")),
        body.path("series").get(0).path("bucket").asText());
    // 边界：第 6 天在窗内、第 7 天在窗外。第 6 天那笔是连接测试，默认被排除，
    // 因此它的桶计数为 0（不是缺桶）；第 7 天那笔生产调用完全不产生桶。
    assertEquals(0, bucketCalls(body.path("series"), anchor.minusDays(6)));
    assertFalse(hasBucket(body.path("series"), anchor.minusDays(7)));
    assertEquals(1, bucketCalls(body.path("series"), anchor));
  }

  @Test
  void thirtyDayWindowIncludesDayTwentyNineButNotThirty() throws Exception {
    LocalDate anchor = anchorDay();
    JsonNode body = summaryBoth(SUMMARY + "?window=30d");
    assertEquals("day", body.path("series_granularity").asText());
    JsonNode summary = body.path("summary");
    // 今天 + 1 天×2 + 7 天 + 29 天 ＝ 5 笔；30 天那笔在窗外。
    assertEquals(5, summary.path("calls").asInt());
    assertEquals(1260, summary.path("input_tokens").asInt());
    assertEquals(660, summary.path("output_tokens").asInt());
    assertEquals(1920, summary.path("total_tokens").asInt());
    assertEquals(3505, summary.path("cost_micros").asInt());
    assertEquals(2, summary.path("task_count").asInt());
    assertEquals(shanghaiMidnight(anchor.minusDays(29)), body.path("window_start").asText());
    assertEquals(30, body.path("series").size());
    // 第 29 天在窗内、第 30 天在窗外：边界两侧各钉一次。
    assertEquals(1, bucketCalls(body.path("series"), anchor.minusDays(29)));
    assertFalse(hasBucket(body.path("series"), anchor.minusDays(30)));
  }

  @Test
  void allWindowBucketsByMonthAcrossSixtyDays() throws Exception {
    LocalDate anchor = anchorDay();
    JsonNode body = summaryBoth(SUMMARY + "?window=all");
    // 夹具跨度 90 天 > 60 天阈值，必须走「按月」而不是「按天」。
    assertEquals("month", body.path("series_granularity").asText());
    JsonNode summary = body.path("summary");
    assertEquals(8, summary.path("calls").asInt());
    assertEquals(1, summary.path("failed_calls").asInt());
    assertEquals(1, summary.path("unknown_usage_calls").asInt());
    assertEquals(1, summary.path("unpriced_calls").asInt());
    assertEquals(1296, summary.path("input_tokens").asInt());
    assertEquals(696, summary.path("output_tokens").asInt());
    assertEquals(1992, summary.path("total_tokens").asInt());
    assertEquals(3526, summary.path("cost_micros").asInt());
    assertEquals(2, summary.path("task_count").asInt());
    // 起点是全部生产调用里最早一条（90 天前）所在北京自然日的 00:00，不含 task_id 过滤。
    assertEquals(shanghaiMidnight(anchor.minusDays(90)), body.path("window_start").asText());
    // 月份桶从锚点前 90 天所在月起，到锚点所在月止，逐月连续、无断点。
    assertEquals(expectedMonths(anchor.minusDays(90), anchor), body.path("series").size());
    assertEquals(
        monthLabel(anchor.minusDays(90)), body.path("series").get(0).path("bucket").asText());
    assertEquals(
        monthLabel(anchor),
        body.path("series").get(body.path("series").size() - 1).path("bucket").asText());
    // 桶内汇总非零：最早那月的生产调用（90 天那笔）必须落在首月桶里。
    assertTrue(body.path("series").get(0).path("calls").asInt() > 0);
  }

  @Test
  void includeTestsOnlyAddsConnectionTests() throws Exception {
    // 夹具在 6 天前放了一笔 provider_test：勾选后 7 天窗多一条，其余诊断（models）仍排除。
    JsonNode plain = summaryBoth(SUMMARY + "?window=7d");
    JsonNode withTests = summaryBoth(SUMMARY + "?window=7d&include_tests=true");
    assertFalse(plain.path("include_tests").asBoolean());
    assertTrue(withTests.path("include_tests").asBoolean());
    assertEquals(
        plain.path("summary").path("calls").asInt() + 1,
        withTests.path("summary").path("calls").asInt());
    assertEquals(1207, withTests.path("summary").path("input_tokens").asInt());
    assertEquals(607, withTests.path("summary").path("output_tokens").asInt());
    assertEquals(1814, withTests.path("summary").path("total_tokens").asInt());
    assertEquals(3002, withTests.path("summary").path("cost_micros").asInt());
    // 全窗：勾选只额外纳入那一条 provider_test。
    JsonNode all = summaryBoth(SUMMARY + "?window=all&include_tests=true");
    assertEquals(9, all.path("summary").path("calls").asInt());
  }

  @Test
  void tasksListRespectsRelativeWindows() throws Exception {
    JsonNode today = http.both(TASKS + "?window=today", IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(1, today.path("total").asInt());
    assertEquals(TASK_TODAY, today.path("items").get(0).path("task_id").asText());
    assertEquals("窗口来源·今天", today.path("items").get(0).path("title").asText());
    assertEquals(1, today.path("items").get(0).path("calls").asInt());
    assertEquals(1500, today.path("items").get(0).path("total_tokens").asInt());

    JsonNode week = http.both(TASKS + "?window=7d", IsolatedHttp.ADMIN, "admin", 200);
    assertEquals(2, week.path("total").asInt());
    // recent 按最后一次调用倒序：今天 > 1 天前。
    assertEquals(TASK_TODAY, week.path("items").get(0).path("task_id").asText());
    assertEquals(TASK_OLD, week.path("items").get(1).path("task_id").asText());
    // 任务 B 有 1 天前的一笔未定价调用：费用留空而不是补 0。
    assertTrue(
        week.path("items").get(1).path("cost_micros").isNull(),
        week.path("items").get(1).toString());
  }

  @Test
  void windowEndIsShanghaiOffsetAndNearNow() throws Exception {
    // window_end 是「当前时刻」，两端必然差几微秒，因此上面用归一化比较；
    // 这里单独把它的形状、时区与「接近现在」钉死，免得归一化把真问题一起抹掉。
    var response =
        http.request(IsolatedHttp.JAVA, SUMMARY + "?window=7d", IsolatedHttp.ADMIN, "admin");
    assertEquals(200, response.statusCode(), response.body());
    String end = mapper.readTree(response.body()).path("window_end").asText();
    assertTrue(end.matches("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(\\.\\d{6})?\\+08:00"), end);
    var moment = OffsetDateTime.parse(end).toInstant();
    assertTrue(
        Math.abs(java.time.Duration.between(moment, java.time.Instant.now()).toSeconds()) < 120,
        end);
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

  /**
   * 从库里冻结的批次行读回锚点日期。
   *
   * <p>锚点只在 seed 时写入一次；这里读回而不是重算「今天」，避免探针各自取午夜导致漂移。
   */
  private LocalDate anchorDay() throws Exception {
    var db = new IsolatedPostgres();
    try (Connection connection = db.connect();
        var statement =
            connection.prepareStatement("SELECT created_at FROM import_batches WHERE id = ?")) {
      statement.setObject(1, java.util.UUID.fromString(BATCH));
      try (var rows = statement.executeQuery()) {
        assertTrue(rows.next(), "fixture batch row is missing");
        return rows.getObject(1, OffsetDateTime.class).atZoneSameInstant(SHANGHAI).toLocalDate();
      }
    }
  }

  /** 锚点当天北京 00:00 的 {@code +08:00} ISO 文本，与 Java/Python 两侧输出同形。 */
  private static String shanghaiMidnight(LocalDate day) {
    return ZonedDateTime.of(day.atStartOfDay(), SHANGHAI)
        .format(DateTimeFormatter.ofPattern("uuuu-MM-dd'T'HH:mm:ssxxx"));
  }

  /** 两个日期之间连续的自然月数（含首尾）。 */
  private static int expectedMonths(LocalDate from, LocalDate to) {
    return (to.getYear() - from.getYear()) * 12 + (to.getMonthValue() - from.getMonthValue()) + 1;
  }

  /** 趋势桶的月份标签。 */
  private static String monthLabel(LocalDate day) {
    return day.format(DateTimeFormatter.ofPattern("uuuu-MM"));
  }

  /** 趋势里是否存在某一天的桶（日粒度）。 */
  private static boolean hasBucket(JsonNode series, LocalDate day) {
    String label = day.format(DateTimeFormatter.ofPattern("uuuu-MM-dd"));
    for (JsonNode item : series) {
      if (label.equals(item.path("bucket").asText())) return true;
    }
    return false;
  }

  /** 趋势里某一天桶的调用数；桶不存在时返回 -1。 */
  private static int bucketCalls(JsonNode series, LocalDate day) {
    String label = day.format(DateTimeFormatter.ofPattern("uuuu-MM-dd"));
    for (JsonNode item : series) {
      if (label.equals(item.path("bucket").asText())) return item.path("calls").asInt();
    }
    return -1;
  }
}
