/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/domain/MicrosPrice.java）。 */
package com.mathagent.backend.domain;

import java.math.BigDecimal;

/**
 * 微元金额的十进制展示，对照 Python {@code app/services/settings/usage_accounting.py} 的 {@code format_price}。
 *
 * <p>规则：整元部分照写，小数部分**至少 4 位、最多 6 位** —— 不足 4 位补零，超过 6 位则原样输出 （单价上限 1e9 微元即 1000 元，小数最多 6 位，因此「超过 6
 * 位」实际到不了）。
 *
 * <p>Python 走 {@code Decimal} 除法后 {@code format(..., "f")}，尾随零会被 Decimal 归一化掉； Java 用 {@code
 * movePointLeft(6)} 保留精度，再 {@code stripTrailingZeros()} 对齐同一步归一化 —— 少了这一步， {@code 0} 会输出 {@code
 * 0.000000} 而 Python 给 {@code 0.0000}。
 */
public final class MicrosPrice {
  /** 一元 = 1_000_000 微元，与 Python {@code MICROS_PER_YUAN} 一致。 */
  private static final int MICROS_PER_YUAN = 1_000_000;

  /** 小数位下限：不足四位补零。 */
  private static final int MIN_FRACTION = 4;

  private MicrosPrice() {}

  /** 微元转展示字符串；null 原样返回 null。 */
  public static String format(Integer micros) {
    if (micros == null) return null;
    String plain = new BigDecimal(micros).movePointLeft(6).stripTrailingZeros().toPlainString();
    int dot = plain.indexOf('.');
    String whole = dot < 0 ? plain : plain.substring(0, dot);
    String fraction = dot < 0 ? "" : plain.substring(dot + 1);
    if (fraction.length() < MIN_FRACTION) {
      return whole + "." + (fraction + "0000").substring(0, MIN_FRACTION);
    }
    return whole + "." + fraction;
  }

  /** 微元与元的换算常量，供后续定价入口复用。 */
  public static int microsPerYuan() {
    return MICROS_PER_YUAN;
  }
}
