/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelUsageController.java）。
 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.ModelUsageService;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/**
 * 模型用量的只读查询，对照 Python {@code settings.py} 的三条 {@code /model-usage} 路由。
 *
 * <p>响应直接是 FastAPI 序列化后的字典形状（这些路由在 Python 侧没有 response_model）， 因此这里也返回 {@code Map}，不做多余的 DTO 包装 ——
 * 字段名与嵌套层级就是契约本身。
 */
@RestController
@RequestMapping("/api/v1/settings/model-usage")
public class ModelUsageController {
  /** FastAPI 的 bool 查询参数取值；大小写不敏感。 */
  private static final List<String> TRUE_VALUES = List.of("1", "true", "yes", "on");

  /** 同上。 */
  private static final List<String> FALSE_VALUES = List.of("0", "false", "no", "off");

  private final ModelUsageService usage;

  /** 注入用量查询服务。 */
  public ModelUsageController(ModelUsageService usage) {
    this.usage = usage;
  }

  /**
   * 时间窗内有生产调用的全部导入任务。
   *
   * <p>查询参数按字符串接收再手工解析：Spring 对 {@code int} 绑定失败会给 400， 而 Python 侧一律是 422 加一条 Pydantic 明细，前端只认后者。
   */
  @GetMapping("/tasks")
  public ResponseEntity<Map<String, Object>> tasks(
      @RequestParam(name = "window", defaultValue = "7d") String window,
      @RequestParam(name = "include_tests", defaultValue = "false") String includeTests,
      @RequestParam(name = "sort", defaultValue = "recent") String sort,
      @RequestParam(name = "page", defaultValue = "1") String page,
      @RequestParam(name = "page_size", defaultValue = "20") String pageSize) {
    ModelUsageService.Tasks result =
        usage.listTasks(
            window,
            bool(includeTests, "include_tests"),
            sort,
            integer(page, "page"),
            integer(pageSize, "page_size"));
    Map<String, Object> body = new LinkedHashMap<>();
    body.put("window", result.window());
    body.put("include_tests", result.includeTests());
    body.put("sort", result.sort());
    body.put("page", result.page());
    body.put("page_size", result.pageSize());
    body.put("total", result.total());
    body.put("items", result.items());
    return ResponseEntity.ok(body);
  }

  /** 用量总览：汇总、趋势、按用途与按模型。 */
  @GetMapping("/summary")
  public ResponseEntity<Map<String, Object>> summary(
      @RequestParam(name = "window", defaultValue = "7d") String window,
      @RequestParam(name = "include_tests", defaultValue = "false") String includeTests) {
    return ResponseEntity.ok(usage.summary(window, bool(includeTests, "include_tests")));
  }

  /**
   * 单个导入任务的用量明细。
   *
   * <p>{@code task_id} 按字符串接收再手工解析：Spring 对非法 UUID 会给 400， 而 Python 侧是 422 加一条 Pydantic 明细。
   */
  @GetMapping("/tasks/{task_id}")
  public ResponseEntity<Map<String, Object>> task(
      @PathVariable(name = "task_id") String taskId,
      @RequestParam(name = "include_tests", defaultValue = "false") String includeTests) {
    ModelUsageService.Detail detail = usage.taskDetail(taskId, bool(includeTests, "include_tests"));
    Map<String, Object> body = new LinkedHashMap<>();
    body.put("task", detail.task());
    body.put("truncated", detail.truncated());
    body.put("by_purpose", detail.byPurpose());
    body.put("calls", detail.calls());
    return ResponseEntity.ok(body);
  }

  /** 解析 FastAPI 风格的 bool 查询参数；不认识的取值按 Pydantic 的 bool_parsing 拒绝。 */
  private static boolean bool(String raw, String field) {
    String normalized = raw.toLowerCase(java.util.Locale.ROOT);
    if (TRUE_VALUES.contains(normalized)) return true;
    if (FALSE_VALUES.contains(normalized)) return false;
    throw new ModelUsageService.InvalidUsageQuery(
        "bool_parsing", field, "Input should be a valid boolean", raw);
  }

  /** 解析整数查询参数；非整数按 Pydantic 的 int_parsing 拒绝。 */
  private static int integer(String raw, String field) {
    try {
      return Integer.parseInt(raw);
    } catch (NumberFormatException error) {
      throw new ModelUsageService.InvalidUsageQuery(
          "int_parsing",
          field,
          "Input should be a valid integer, unable to parse string as an integer",
          raw);
    }
  }
}
