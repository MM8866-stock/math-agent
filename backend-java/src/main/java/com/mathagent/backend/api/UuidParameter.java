package com.mathagent.backend.api;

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
    String value = input;
    int prefix = 0;
    boolean wrapped = false;
    // Pydantic 接受三种等价写法：urn:uuid: 前缀、花括号包裹、32 位无连字符。
    if (value.startsWith("urn:uuid:")) {
      prefix = 9;
      value = value.substring(9);
      wrapped = true;
    } else if (value.startsWith("{") && value.endsWith("}")) {
      prefix = 1;
      value = value.substring(1, value.length() - 1);
      wrapped = true;
    }
    for (int i = 0; i < value.length(); ) {
      int cp = value.codePointAt(i);
      if (!(cp >= '0' && cp <= '9')
          && !(cp >= 'a' && cp <= 'f')
          && !(cp >= 'A' && cp <= 'F')
          && cp != '-') {
        throw error(
            field,
            input,
            "invalid character: found `"
                + new String(Character.toChars(cp))
                + "` at "
                + (prefix + i + 1));
      }
      i += Character.charCount(cp);
    }
    // 无连字符形式补回连字符后再交给 UUID.fromString；其余形式按 5 组逐组校验长度。
    if (!wrapped && !value.contains("-")) {
      if (value.length() != 32)
        throw error(
            field,
            input,
            "invalid length: expected length 32 for simple format, found " + value.length());
      value =
          value.substring(0, 8)
              + "-"
              + value.substring(8, 12)
              + "-"
              + value.substring(12, 16)
              + "-"
              + value.substring(16, 20)
              + "-"
              + value.substring(20);
    } else {
      String[] groups = value.split("-", -1);
      if (groups.length != 5)
        throw error(field, input, "invalid group count: expected 5, found " + groups.length);
      int[] sizes = {8, 4, 4, 4, 12};
      for (int i = 0; i < sizes.length; i++) {
        if (groups[i].length() != sizes[i])
          throw error(
              field,
              input,
              "invalid group length in group "
                  + i
                  + ": expected "
                  + sizes[i]
                  + ", found "
                  + groups[i].length());
      }
    }
    return UUID.fromString(value);
  }

  private static RequestValidation error(String field, String input, String reason) {
    return new RequestValidation(
        "uuid_parsing",
        "path",
        field,
        "Input should be a valid UUID, " + reason,
        input,
        Map.of("error", reason));
  }
}
