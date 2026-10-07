/**
 * 模块职责：Java 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/api/AssetHeadersTest.java）。
 */
package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;

import java.nio.file.attribute.FileTime;
import java.util.List;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;

/**
 * 文件响应头与 Python 参考的逐字节一致性。
 *
 * <p>期望值由后端 venv 直接调用 {@code starlette.responses.FileResponse} 用到的同一批标准库函数生成 （{@code
 * urllib.parse.quote}、{@code hashlib.md5}、{@code email.utils.formatdate}、{@code repr(float)}），
 * 不是手算或从 Java 实现反推。这些头出现在对外响应里，属于契约。
 */
class AssetHeadersTest {
  @Test
  void pythonFloatReprMatchesPythonRepr() {
    // repr(float) 的定点/科学切换阈值是 -4 <= k < 16，与 Java Double.toString 的阈值不同。
    List<Object[]> vectors =
        List.of(
            new Object[] {1767225600.0, "1767225600.0"},
            new Object[] {1767225600.5, "1767225600.5"},
            new Object[] {1767225600.123456, "1767225600.123456"},
            new Object[] {0.0, "0.0"},
            new Object[] {-0.0, "-0.0"},
            new Object[] {1.0, "1.0"},
            new Object[] {1e15, "1000000000000000.0"},
            new Object[] {1e16, "1e+16"},
            new Object[] {1.5e16, "1.5e+16"},
            new Object[] {1e-4, "0.0001"},
            new Object[] {1e-5, "1e-05"},
            new Object[] {1.23e-5, "1.23e-05"},
            new Object[] {123.456, "123.456"},
            new Object[] {1e17, "1e+17"},
            new Object[] {2.5, "2.5"},
            new Object[] {100.0, "100.0"},
            new Object[] {1e-7, "1e-07"},
            new Object[] {3.14159265358979, "3.14159265358979"});
    for (Object[] vector : vectors) {
      assertEquals(
          vector[1], AssetHeaders.pythonFloatRepr((Double) vector[0]), vector[0].toString());
    }
  }

  @Test
  void contentDispositionMatchesPythonQuoteRules() {
    assertEquals(
        "inline; filename=\"parity-fixed.pdf\"",
        AssetHeaders.contentDisposition("parity-fixed.pdf", "inline"));
    // quote 的 safe='/' 让斜杠保持原样，因此仍走 filename= 分支。
    assertEquals(
        "inline; filename=\"a/b.pdf\"", AssetHeaders.contentDisposition("a/b.pdf", "inline"));
    assertEquals(
        "inline; filename*=utf-8''%E5%8D%B7.pdf",
        AssetHeaders.contentDisposition("卷.pdf", "inline"));
    assertEquals(
        "inline; filename*=utf-8''a%20b.pdf", AssetHeaders.contentDisposition("a b.pdf", "inline"));
    assertEquals(
        "inline; filename*=utf-8''%E8%AF%95%E5%8D%B7%281%29.pdf",
        AssetHeaders.contentDisposition("试卷(1).pdf", "inline"));
    assertEquals(
        "inline; filename*=utf-8''100%25.pdf",
        AssetHeaders.contentDisposition("100%.pdf", "inline"));
    assertEquals(
        "attachment; filename=\"a.pdf\"", AssetHeaders.contentDisposition("a.pdf", "attachment"));
  }

  @Test
  void etagMatchesPythonMd5OfReprAndSize() {
    assertEquals(
        "\"f8f7a13a850d7c91bf473670827ad032\"",
        AssetHeaders.etag(FileTime.from(1767225600L, TimeUnit.SECONDS), 12345L));
    assertEquals(
        "\"347dc55296e11aeaf3b3af42b25e7874\"",
        AssetHeaders.etag(FileTime.from(1767225600500L, TimeUnit.MILLISECONDS), 0L));
  }

  @Test
  void lastModifiedMatchesFormatdate() {
    assertEquals(
        "Thu, 01 Jan 2026 00:00:00 GMT",
        AssetHeaders.lastModified(FileTime.from(1767225600L, TimeUnit.SECONDS)));
    // 亚秒部分按截断丢弃，不四舍五入。
    assertEquals(
        "Thu, 01 Jan 2026 00:00:00 GMT",
        AssetHeaders.lastModified(FileTime.from(1767225600500L, TimeUnit.MILLISECONDS)));
    assertEquals(
        "Thu, 01 Jan 1970 00:00:00 GMT",
        AssetHeaders.lastModified(FileTime.from(0L, TimeUnit.SECONDS)));
  }

  @Test
  void secondsWithFractionKeepsNanosecondPrecision() {
    // 用「总纳秒除以 1e9」会先丢精度，得到与 Python st_mtime 不同的浮点。
    assertEquals(
        1767225600.25,
        AssetHeaders.secondsWithFraction(FileTime.from(1767225600250L, TimeUnit.MILLISECONDS)));
    assertEquals(
        1767225600.0,
        AssetHeaders.secondsWithFraction(FileTime.from(1767225600L, TimeUnit.SECONDS)));
  }
}
