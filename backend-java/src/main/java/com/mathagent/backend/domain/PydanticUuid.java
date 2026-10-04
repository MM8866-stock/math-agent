/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/domain/PydanticUuid.java）。 */
package com.mathagent.backend.domain;

import java.util.UUID;

/**
 * Pydantic 2.13 的 UUID 语法，路径参数与请求体共用。
 *
 * <p>错误文案是契约的一部分：FastAPI 的 422 明细会把 {@code Input should be a valid UUID, <reason>} 原样返回， 因此这里只负责给出
 * reason，由调用方决定 loc（路径参数还是请求体字段）。
 */
public final class PydanticUuid {
  private PydanticUuid() {}

  /** 解析失败：{@code reason} 是 Pydantic 的 detail 片段。 */
  public static final class Invalid extends RuntimeException {
    private final String reason;

    /** 记录 Pydantic 风格的失败原因。 */
    public Invalid(String reason) {
      super(reason);
      this.reason = reason;
    }

    /** Pydantic 的失败原因文本。 */
    public String reason() {
      return reason;
    }
  }

  /** 按 Pydantic 的 UUID 语法解析输入，失败时抛 {@link Invalid}。 */
  public static UUID parse(String input) {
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
        throw new Invalid(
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
        throw new Invalid(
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
        throw new Invalid("invalid group count: expected 5, found " + groups.length);
      int[] sizes = {8, 4, 4, 4, 12};
      for (int i = 0; i < sizes.length; i++) {
        if (groups[i].length() != sizes[i])
          throw new Invalid(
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
}
