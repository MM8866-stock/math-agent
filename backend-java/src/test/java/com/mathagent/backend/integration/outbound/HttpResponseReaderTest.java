/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/test/java/com/mathagent/backend/integration/outbound/HttpResponseReaderTest.java）。
 */
package com.mathagent.backend.integration.outbound;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import org.junit.jupiter.api.Test;

/**
 * 出站响应解析与限额的行为。
 *
 * <p>限额是安全属性：上游返回一个几 GB 的响应体，内存会被直接吃掉。所以这里不仅验「能读对」， 更验「超限立即失败」与「缺长度时按空体而不是猜一个长度」。全部用内存流，不依赖网络。
 */
class HttpResponseReaderTest {

  private static HttpResponseReader.Response read(String raw) throws IOException {
    InputStream input = new ByteArrayInputStream(raw.getBytes(StandardCharsets.ISO_8859_1));
    return HttpResponseReader.read(input);
  }

  @Test
  void readsContentLengthBody() throws Exception {
    var response =
        read("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}");
    assertEquals(200, response.status());
    assertEquals("application/json", response.header("Content-Type"));
    assertEquals("{}", response.text());
  }

  @Test
  void readsChunkedBody() throws Exception {
    var response =
        read("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n");
    assertEquals(200, response.status());
    assertEquals("{}", response.text());
  }

  @Test
  void chunkedWithExtensionsAndTrailers() throws Exception {
    var response =
        read(
            "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2;a=b\r\n{}\r\n0\r\nX-T: 1\r\n\r\n");
    assertEquals("{}", response.text());
  }

  @Test
  void missingLengthMeansEmptyBodyNotGuessed() throws Exception {
    // 204/304 就是这种形状：没有长度头，也不该去读到流尾。
    var response = read("HTTP/1.1 204 No Content\r\n\r\n");
    assertEquals(204, response.status());
    assertEquals(0, response.body().length);
    assertNull(response.header("content-length"));
  }

  @Test
  void oversizedContentLengthFailsBeforeReading() {
    assertThrows(
        HttpResponseReader.ResponseTooLarge.class,
        () -> read("HTTP/1.1 200 OK\r\nContent-Length: 99999999\r\n\r\n"));
  }

  @Test
  void oversizedChunkedFailsWhileReading() {
    // 分块编码下长度是逐块给出的，必须在读到超限那一刻就失败，不能读完再判断。
    String chunk = "FFFF\r\n" + "a".repeat(0xFFFF) + "\r\n";
    assertThrows(
        HttpResponseReader.ResponseTooLarge.class,
        () -> read("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + chunk.repeat(17)));
  }

  @Test
  void malformedResponsesAreRejected() {
    assertThrows(HttpResponseReader.MalformedResponse.class, () -> read(""));
    assertThrows(HttpResponseReader.MalformedResponse.class, () -> read("not-http\r\n\r\n"));
    assertThrows(HttpResponseReader.MalformedResponse.class, () -> read("HTTP/1.1 abc\r\n\r\n"));
    assertThrows(
        HttpResponseReader.MalformedResponse.class,
        () -> read("HTTP/1.1 200 OK\r\nNoColonHere\r\n\r\n"));
    assertThrows(
        HttpResponseReader.MalformedResponse.class,
        () -> read("HTTP/1.1 200 OK\r\nContent-Length: abc\r\n\r\n"));
    assertThrows(
        HttpResponseReader.MalformedResponse.class,
        () -> read("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n"));
  }

  @Test
  void truncatedBodyIsRejected() {
    assertThrows(
        HttpResponseReader.MalformedResponse.class,
        () -> read("HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nshort"));
  }

  @Test
  void duplicateHeadersTakeTheLastValue() throws Exception {
    var response = read("HTTP/1.1 200 OK\r\nX-A: 1\r\nX-A: 2\r\nContent-Length: 0\r\n\r\n");
    assertEquals("2", response.header("x-a"));
  }
}
