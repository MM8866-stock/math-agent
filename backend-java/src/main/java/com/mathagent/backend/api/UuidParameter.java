package com.mathagent.backend.api;

import com.mathagent.backend.domain.PydanticUuid;
import java.util.Map;
import java.util.UUID;

/** UUID path parameter grammar and diagnostics verified against Pydantic 2.13.4. */
final class UuidParameter {
  private UuidParameter() {}

  /** 解析 paper_id 路径参数，等价于 {@code parse(input, "paper_id")}。 */
  static UUID parse(String input) {
    return parse(input, "paper_id");
  }

  /** 按 Pydantic 的 UUID 语法解析输入；不合法时抛出带字段名与定位信息的 422。 */
  static UUID parse(String input, String field) {
    try {
      return PydanticUuid.parse(input);
    } catch (PydanticUuid.Invalid error) {
      throw new RequestValidation(
          "uuid_parsing",
          "path",
          field,
          "Input should be a valid UUID, " + error.reason(),
          input,
          Map.of("error", error.reason()));
    }
  }
}
