/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/domain/MicrosPrice.java）。 */
package com.mathagent.backend.domain;

import java.math.BigDecimal;
import java.util.regex.Pattern;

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

  /** 单价的合法形状：最多 4 位整数、最多 6 位小数。刻意不接受符号、指数与前导零 —— 单价的四舍五入方向错了，费用页就会给出错误金额，所以形状收得比"能解析"更紧。 */
  private static final Pattern PRICE_PATTERN = Pattern.compile("\\d{1,4}(?:\\.\\d{1,6})?");

  /** 单价上限：1000 元 / 百万 token。 */
  private static final BigDecimal MAX_PRICE_MICROS = new BigDecimal(1_000_000_000);

  private MicrosPrice() {}

  /** 单价字符串不合法：与 Python 的 {@code ValueError} 同义，由调用方翻成 422。 */
  public static final class InvalidPrice extends RuntimeException {
    /** 统一消息，不回显输入值。 */
    public InvalidPrice() {
      super("price is invalid");
    }
  }

  /**
   * 十进制人民币单价转微元，对照 Python {@code parse_price}；{@code null} 表示未定价。
   *
   * <p>与 {@link #format} 互为逆：解析不出来的输入一律拒绝，不做"尽量猜"的兜底 —— 猜错方向的代价是把费用算错，而不是报错。
   */
  public static Integer parse(String text) {
    if (text == null) return null;
    // Python 的正则 \d 匹配 Unicode 十进制数字，Decimal 也照收（例如全角 '１'）；
    // Java 默认只认 ASCII，因此先把数字归一到 ASCII 再匹配，避免比 Python 更严而拒掉合法输入。
    String normalized = asciiDigits(text.strip());
    if (normalized.isEmpty() || !PRICE_PATTERN.matcher(normalized).matches()) {
      throw new InvalidPrice();
    }
    BigDecimal micros = new BigDecimal(normalized).movePointRight(6);
    if (micros.signum() < 0 || micros.compareTo(MAX_PRICE_MICROS) > 0) throw new InvalidPrice();
    return micros.toBigIntegerExact().intValueExact();
  }

  /** 把 Unicode 十进制数字归一到 ASCII；其余字符原样保留，交给模式校验。 */
  private static String asciiDigits(String value) {
    StringBuilder out = new StringBuilder(value.length());
    for (char c : value.toCharArray()) {
      out.append(Character.isDigit(c) ? (char) ('0' + Character.digit(c, 10)) : c);
    }
    return out.toString();
  }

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
