/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ErrorResponses.java）。 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.util.LinkedHashMap;
import java.util.Map;

/** Python error_response 在当前应用没有 request_id 中间件，故这里始终为 null。 */
public final class ErrorResponses {
  private ErrorResponses() {}

  /** 构造 Python 形状的错误信封：{@code {"error": {code, message, request_id, details?}}}。 */
  public static Map<String, Object> body(String code, String message, Object details) {
    Map<String, Object> error = new LinkedHashMap<>();
    error.put("code", code);
    error.put("message", message);
    error.put("request_id", null);
    if (details != null) error.put("details", details);
    return Map.of("error", error);
  }

  /** 直接把错误信封写进响应体，并固定 JSON 内容类型；供过滤器等 MVC 之外的位置调用。 */
  public static void write(
      HttpServletResponse response, ObjectMapper mapper, int status, String code, String message)
      throws IOException {
    response.setStatus(status);
    response.setContentType("application/json;charset=UTF-8");
    mapper.writeValue(response.getOutputStream(), body(code, message, null));
  }
}
