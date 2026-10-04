/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/QueryParameters.java）。 */
package com.mathagent.backend.api;

import jakarta.servlet.http.HttpServletRequest;
import java.math.BigInteger;
import java.util.List;
import java.util.Map;

/** FastAPI/Pydantic 查询参数语义的共用实现；422 detail 形状与既有 papers 入口完全一致。 */
final class QueryParameters {
  private QueryParameters() {}

  /** 重复的标量 Query 与 FastAPI 一致：取最后一项，不额外拒绝。 */
  static String last(HttpServletRequest request, String name) {
    String[] values = request.getParameterValues(name);
    if (values == null || values.length == 0) return null;
    return values[values.length - 1];
  }

  /** 与 Python `page: int = Query(1, ge=1)` 一致：无上界，只校验整数与下界。 */
  static BigInteger page(String value) {
    if (value == null) return BigInteger.ONE;
    BigInteger parsed;
    try {
      parsed = new BigInteger(value);
    } catch (NumberFormatException ex) {
      throw new RequestValidation(
          "int_parsing",
          "query",
          "page",
          "Input should be a valid integer, unable to parse string as an integer",
          value,
          null);
    }
    if (parsed.signum() < 1) {
      throw new RequestValidation(
          "greater_than_equal",
          "query",
          "page",
          "Input should be greater than or equal to 1",
          value,
          Map.of("ge", 1));
    }
    return parsed;
  }

  /** 解析带下界与可选上界的尺寸参数；下界固定为 1，缺省时返回 fallback。 */
  static int size(String name, String value, int fallback, Integer max) {
    if (value == null) return fallback;
    int parsed = integer(name, value);
    if (parsed < 1) {
      throw new RequestValidation(
          "greater_than_equal",
          "query",
          name,
          "Input should be greater than or equal to 1",
          value,
          Map.of("ge", 1));
    }
    if (max != null && parsed > max) {
      throw new RequestValidation(
          "less_than_equal",
          "query",
          name,
          "Input should be less than or equal to " + max,
          value,
          Map.of("le", max));
    }
    return parsed;
  }

  /** 解析整型查询参数；无法解析时抛 422 int_parsing。 */
  static int integer(String name, String value) {
    try {
      return Integer.parseInt(value);
    } catch (NumberFormatException ex) {
      throw new RequestValidation(
          "int_parsing",
          "query",
          name,
          "Input should be a valid integer, unable to parse string as an integer",
          value,
          null);
    }
  }

  /** 与 Pydantic 枚举校验一致的 422：允许值清单同时进入 msg 与 ctx.expected。 */
  static String enumValue(String name, String value, List<String> allowed) {
    if (value == null) return null;
    if (allowed.contains(value)) return value;
    String expected = expectedText(allowed);
    throw new RequestValidation(
        "enum", "query", name, "Input should be " + expected, value, Map.of("expected", expected));
  }

  /** 按 Pydantic 的措辞把允许值列表拼成 "'a', 'b' or 'c'" 形式。 */
  static String expectedText(List<String> allowed) {
    List<String> quoted = allowed.stream().map(value -> "'" + value + "'").toList();
    if (quoted.size() == 1) return quoted.get(0);
    return String.join(", ", quoted.subList(0, quoted.size() - 1))
        + " or "
        + quoted.get(quoted.size() - 1);
  }
}
