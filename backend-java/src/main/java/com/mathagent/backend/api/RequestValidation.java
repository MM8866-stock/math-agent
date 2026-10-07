/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/RequestValidation.java）。
 */
package com.mathagent.backend.api;

import java.util.List;
import java.util.Map;

/** FastAPI/Pydantic 查询参数的常用 422 结构（细节差异见 README）。 */
public final class RequestValidation extends RuntimeException {
  private final List<Map<String, Object>> detail;

  /** 构造单条 Pydantic 风格校验错误：type/loc/msg/input 必有，ctx 可空。 */
  public RequestValidation(
      String type,
      String location,
      String field,
      String message,
      Object input,
      Map<String, Object> context) {
    var item = new java.util.LinkedHashMap<String, Object>();
    item.put("type", type);
    item.put("loc", List.of(location, field));
    item.put("msg", message);
    item.put("input", input);
    if (context != null) item.put("ctx", context);
    this.detail = List.of(item);
  }

  /** 构造带完整 loc 的 Pydantic 风格校验错误；请求体里的嵌套项需要多于两段的定位。 */
  public RequestValidation(
      String type,
      List<Object> location,
      String message,
      Object input,
      Map<String, Object> context) {
    var item = new java.util.LinkedHashMap<String, Object>();
    item.put("type", type);
    item.put("loc", List.copyOf(location));
    item.put("msg", message);
    item.put("input", input);
    if (context != null) item.put("ctx", context);
    this.detail = List.of(item);
  }

  /** 返回 FastAPI 形状的 422 明细列表，由 ApiErrors 原样写入 {@code detail}。 */
  public List<Map<String, Object>> detail() {
    return detail;
  }
}
