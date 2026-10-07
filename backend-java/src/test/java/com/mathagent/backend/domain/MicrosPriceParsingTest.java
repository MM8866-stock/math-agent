/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/test/java/com/mathagent/backend/domain/MicrosPriceParsingTest.java）。
 */
package com.mathagent.backend.domain;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.io.InputStream;
import org.junit.jupiter.api.Test;

/**
 * 单价解析的契约，取值全部由 Python 生成（`price-parsing.json`）。
 *
 * <p>解析与格式化互为逆，所以向量里两个方向都固定了：解析成功时同时给出格式化回显。 边界（几位整数、几位小数、上限、前导零、科学计数）必须逐值对齐 —— 单价的舍入方向错了，
 * 费用页给出的就是错误金额。
 */
class MicrosPriceParsingTest {
  private static final ObjectMapper JSON = new ObjectMapper();

  private static JsonNode vectors() throws IOException {
    try (InputStream stream =
        MicrosPriceParsingTest.class.getResourceAsStream("/price-parsing.json")) {
      assertTrue(stream != null, "price-parsing.json 必须在测试类路径上");
      return JSON.readTree(stream);
    }
  }

  @Test
  void parsingAndFormattingMatchPython() throws Exception {
    JsonNode cases = vectors().get("cases");
    assertTrue(cases.size() > 0);
    int accepted = 0;
    for (JsonNode vector : cases) {
      JsonNode input = vector.get("input");
      String text = input.isNull() ? null : input.asText();
      JsonNode parsed = vector.get("parsed");
      if (parsed.has("error")) {
        assertThrows(
            MicrosPrice.InvalidPrice.class, () -> MicrosPrice.parse(text), String.valueOf(text));
        continue;
      }
      Integer micros;
      try {
        micros = MicrosPrice.parse(text);
      } catch (MicrosPrice.InvalidPrice error) {
        throw new AssertionError("本该解析成功却被拒: " + text);
      }
      if (parsed.get("ok").isNull()) {
        assertNull(micros, String.valueOf(text));
      } else {
        assertEquals(parsed.get("ok").asInt(), micros.intValue(), String.valueOf(text));
        assertEquals(
            vector.get("formatted").get("ok").asText(),
            MicrosPrice.format(micros),
            "往返不一致: " + text);
      }
      accepted++;
    }
    assertTrue(accepted > 0, "必须有解析成功的样本");
  }

  @Test
  void roundTripIsStableForTypicalPrices() {
    // 先格式化再解析必须回到同一个微元值 —— 两个方向的边界要能对上。
    for (String text : new String[] {"0", "1", "1.5", "0.000001", "1000", "123.456789"}) {
      Integer micros = MicrosPrice.parse(text);
      assertEquals(micros, MicrosPrice.parse(MicrosPrice.format(micros)), text);
    }
  }

  @Test
  void fullwidthDigitsAreAcceptedLikePython() {
    // Python 的 \d 匹配 Unicode 十进制数字，Java 默认只认 ASCII —— 归一步骤不能漏。
    assertEquals(MicrosPrice.parse("1"), MicrosPrice.parse("\uFF11"));
  }
}
