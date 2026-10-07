/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/AssetHeaders.java）。 */
package com.mathagent.backend.api;

import java.nio.charset.StandardCharsets;
import java.nio.file.attribute.FileTime;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.HexFormat;
import java.util.Locale;
import java.util.concurrent.TimeUnit;

/**
 * 文件响应头的逐字节复刻，对照 Starlette {@code FileResponse}。
 *
 * <p>Python 参考的实现细节决定了这里的每个分支：{@code Content-Disposition} 走 {@code urllib.parse.quote} 的
 * 安全字符集；{@code ETag} 是 {@code md5(str(st_mtime) + "-" + str(st_size))}，因此需要按 Python 的浮点 {@code
 * repr} 规则而不是 Java 的 {@code Double.toString} 规则格式化修改时间；{@code Last-Modified} 走 {@code
 * email.utils.formatdate} 的固定英文与两位日格式。三者都不允许用「看起来差不多」的写法代替。
 */
final class AssetHeaders {
  /** 不带前导零的日、固定英文月份缩写 —— 与 email.utils.formatdate 的输出一致。 */
  private static final DateTimeFormatter HTTP_DATE =
      DateTimeFormatter.ofPattern("EEE, dd MMM yyyy HH:mm:ss 'GMT'", Locale.ENGLISH)
          .withZone(ZoneOffset.UTC);

  /** Python {@code urllib.parse.quote} 的默认安全字符集（外加调用方传入的 {@code safe}）。 */
  private static final String ALWAYS_SAFE =
      "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-~";

  private AssetHeaders() {}

  /** {@code Content-Disposition}：可原样引用时用 filename=，否则退到 RFC 5987 的 filename*。 */
  static String contentDisposition(String filename, String dispositionType) {
    String quoted = quote(filename);
    if (!quoted.equals(filename)) {
      return dispositionType + "; filename*=utf-8''" + quoted;
    }
    return dispositionType + "; filename=\"" + filename + "\"";
  }

  /** {@code ETag}：Python 侧用修改时间的浮点 repr 与十进制长度拼串后取 md5，并带引号返回。 */
  static String etag(FileTime lastModified, long size) {
    String base = pythonFloatRepr(secondsWithFraction(lastModified)) + "-" + size;
    try {
      MessageDigest digest = MessageDigest.getInstance("MD5");
      return "\""
          + HexFormat.of().formatHex(digest.digest(base.getBytes(StandardCharsets.UTF_8)))
          + "\"";
    } catch (NoSuchAlgorithmException error) {
      throw new IllegalStateException(error);
    }
  }

  /** {@code Last-Modified}：秒级截断后按 HTTP 日期格式输出。 */
  static String lastModified(FileTime lastModified) {
    return HTTP_DATE.format(Instant.ofEpochSecond(lastModified.to(TimeUnit.SECONDS)));
  }

  /**
   * Python {@code st_mtime} 的等价值：整数秒加上纳秒余数除以 1e9。
   *
   * <p>不能写成「总纳秒除以 1e9」—— 秒乘以 1e9 会先丢精度，得到的浮点与 Python 的不同。
   */
  static double secondsWithFraction(FileTime lastModified) {
    long seconds = lastModified.to(TimeUnit.SECONDS);
    long nanos = lastModified.to(TimeUnit.NANOSECONDS);
    return (double) seconds + (double) (nanos - seconds * 1_000_000_000L) / 1e9;
  }

  /** Python {@code urllib.parse.quote(value, safe='/')}：保留安全字符与斜杠，其余按 UTF-8 百分号编码。 */
  static String quote(String value) {
    StringBuilder output = new StringBuilder();
    for (byte raw : value.getBytes(StandardCharsets.UTF_8)) {
      int unsigned = raw & 0xff;
      char character = (char) unsigned;
      if (unsigned < 0x80 && (ALWAYS_SAFE.indexOf(character) >= 0 || character == '/')) {
        output.append(character);
      } else {
        output.append('%');
        output.append(Character.toUpperCase(Character.forDigit((unsigned >> 4) & 0xf, 16)));
        output.append(Character.toUpperCase(Character.forDigit(unsigned & 0xf, 16)));
      }
    }
    return output.toString();
  }

  /**
   * Python {@code repr(float)}：最短可回环十进制，定点与科学的切换阈值为 {@code -4 <= k < 16}。
   *
   * <p>Java 的 {@code Double.toString} 同样给出最短可回环表示，但指数阈值不同（10^7 就转科学计数）， 且整数值写成 {@code
   * 1.0E16}。这里解析出有效数字与十进制指数后按 Python 的规则重新排版。
   */
  static String pythonFloatRepr(double value) {
    if (Double.isNaN(value)) return "nan";
    if (Double.isInfinite(value)) return value > 0 ? "inf" : "-inf";
    String java = Double.toString(Math.abs(value));
    boolean negative = Double.doubleToRawLongBits(value) < 0;

    int exponentAt = java.indexOf('E');
    int scale = exponentAt < 0 ? 0 : Integer.parseInt(java.substring(exponentAt + 1));
    String mantissa = exponentAt < 0 ? java : java.substring(0, exponentAt);
    int pointAt = mantissa.indexOf('.');
    String before = mantissa.substring(0, pointAt);
    String after = mantissa.substring(pointAt + 1);

    String digits = (before + after).replaceFirst("0+$", "");
    if (digits.isEmpty()) digits = "0";
    // 首位数字的十进制指数：小数点前的位数减一，再加科学计数法的指数。
    int scaleOfLeading = before.length() - 1 + scale;

    String magnitude;
    if (scaleOfLeading >= -4 && scaleOfLeading < 16) {
      magnitude = fixed(digits, scaleOfLeading);
    } else {
      String head = digits.substring(0, 1);
      String tail = digits.length() > 1 ? "." + digits.substring(1) : "";
      magnitude = head + tail + String.format(Locale.ROOT, "e%+03d", scaleOfLeading);
    }
    return negative ? "-" + magnitude : magnitude;
  }

  /** 定点排版：指数非负时左侧补零，为负时右侧补零，纯整数补 {@code .0}。 */
  private static String fixed(String digits, int scaleOfLeading) {
    String integer;
    String fraction;
    if (scaleOfLeading >= 0) {
      if (digits.length() > scaleOfLeading + 1) {
        integer = digits.substring(0, scaleOfLeading + 1);
        fraction = digits.substring(scaleOfLeading + 1);
      } else {
        integer = digits + "0".repeat(scaleOfLeading + 1 - digits.length());
        fraction = "";
      }
    } else {
      integer = "0";
      fraction = "0".repeat(-scaleOfLeading - 1) + digits;
    }
    return fraction.isEmpty() ? integer + ".0" : integer + "." + fraction;
  }
}
