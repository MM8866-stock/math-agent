/**
 * 模块职责：Java 后端迁移实现（backend-java/src/test/java/com/mathagent/backend/domain/MicrosPriceTest.java）。
 */
package com.mathagent.backend.domain;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

import org.junit.jupiter.api.Test;

/**
 * 微元金额展示的契约，取值全部由 Python {@code format_price} 生成。
 *
 * <p>容易做错的是两处：尾随零的归一化（{@code 0} 必须给 {@code 0.0000} 而不是 {@code 0.000000}），
 * 以及「不足四位补零、够四位原样」的分界（{@code 0.001} → {@code 0.0010}，但 {@code 0.00001} 保持五位）。
 */
class MicrosPriceTest {
  @Test
  void matchesPythonFormatPrice() {
    assertEquals("0.0000", MicrosPrice.format(0));
    assertEquals("0.000001", MicrosPrice.format(1));
    assertEquals("0.000009", MicrosPrice.format(9));
    assertEquals("0.00001", MicrosPrice.format(10));
    assertEquals("0.0001", MicrosPrice.format(100));
    assertEquals("0.0010", MicrosPrice.format(1000));
    assertEquals("0.0100", MicrosPrice.format(10000));
    assertEquals("0.1000", MicrosPrice.format(100000));
    assertEquals("0.999999", MicrosPrice.format(999999));
    assertEquals("1.0000", MicrosPrice.format(1000000));
    assertEquals("1.5000", MicrosPrice.format(1500000));
    assertEquals("123.456789", MicrosPrice.format(123456789));
    assertEquals("1000.0000", MicrosPrice.format(1000000000));
    assertEquals("0.000005", MicrosPrice.format(5));
    assertEquals("0.00005", MicrosPrice.format(50));
    assertEquals("0.0005", MicrosPrice.format(500));
  }

  @Test
  void keepsNullAsNull() {
    assertNull(MicrosPrice.format(null));
  }
}
