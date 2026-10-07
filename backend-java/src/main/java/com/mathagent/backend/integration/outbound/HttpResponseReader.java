/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/outbound/HttpResponseReader.java）。
 */
package com.mathagent.backend.integration.outbound;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;

/**
 * 出站响应的解析与限额，对照 Python {@code provider_gateway} 的响应读取。
 *
 * <p>限额是安全属性而不是优化：上游返回一个几 GB 的响应体，内存会被直接吃掉。因此**边读边计数**， 一旦超过上限立即失败，而不是读完再判断。
 *
 * <p>只支持 HTTP/1.1 的两种定长形式（{@code Content-Length} 与 {@code chunked}）。缺两者时按 「没有响应体」处理 —— 这正是 204/304
 * 的语义，而不是猜一个长度。
 */
public final class HttpResponseReader {
  /** 响应体上限：1 MiB，与 Python 的 {@code _MAX_RESPONSE_BYTES} 一致。 */
  public static final int MAX_RESPONSE_BYTES = 1024 * 1024;

  /** 状态行与响应头合计的上限：防止无限头把内存吃光。 */
  private static final int MAX_HEADER_BYTES = 64 * 1024;

  private HttpResponseReader() {}

  /** 读出的响应。 */
  public record Response(int status, Map<String, String> headers, byte[] body) {

    /** 响应头的值，名字按小写匹配；缺失返回 null。 */
    public String header(String name) {
      return headers.get(name.toLowerCase(Locale.ROOT));
    }

    /** 响应体按 UTF-8 解码；调用方负责确认它确实是文本。 */
    public String text() {
      return new String(body, StandardCharsets.UTF_8);
    }
  }

  /** 响应体超限：与 Python 的响应限额失败同义。 */
  public static final class ResponseTooLarge extends IOException {
    /** 统一消息，不回显实际长度。 */
    public ResponseTooLarge() {
      super("model provider response exceeds the size limit");
    }
  }

  /** 响应格式非法（状态行、头或分块编码）。 */
  public static final class MalformedResponse extends IOException {
    /** 统一消息，不回显原始字节。 */
    public MalformedResponse() {
      super("model provider response is malformed");
    }
  }

  /** 从流里读出一个完整响应；超限或格式非法时抛对应的 IOException。 */
  public static Response read(InputStream input) throws IOException {
    String statusLine = readLine(input);
    if (statusLine == null) throw new MalformedResponse();
    int status = parseStatus(statusLine);
    Map<String, String> headers = readHeaders(input);
    byte[] body = readBody(input, headers);
    return new Response(status, headers, body);
  }

  /** 解析 {@code HTTP/1.1 200 OK} 里的状态码。 */
  private static int parseStatus(String statusLine) throws MalformedResponse {
    String[] parts = statusLine.split(" ", 3);
    if (parts.length < 2 || !parts[0].startsWith("HTTP/")) throw new MalformedResponse();
    try {
      int status = Integer.parseInt(parts[1]);
      if (status < 100 || status > 599) throw new MalformedResponse();
      return status;
    } catch (NumberFormatException error) {
      throw new MalformedResponse();
    }
  }

  /** 逐行读响应头直到空行；重复的头名按最后一个取值（与多数实现一致）。 */
  private static Map<String, String> readHeaders(InputStream input) throws IOException {
    Map<String, String> headers = new LinkedHashMap<>();
    int total = 0;
    while (true) {
      String line = readLine(input);
      if (line == null) throw new MalformedResponse();
      if (line.isEmpty()) return headers;
      total += line.length();
      if (total > MAX_HEADER_BYTES) throw new ResponseTooLarge();
      int colon = line.indexOf(':');
      if (colon <= 0) throw new MalformedResponse();
      headers.put(
          line.substring(0, colon).strip().toLowerCase(Locale.ROOT),
          line.substring(colon + 1).strip());
    }
  }

  /** 按定长或分块读响应体；两者都没有时按空体处理。 */
  private static byte[] readBody(InputStream input, Map<String, String> headers)
      throws IOException {
    String encoding = headers.get("transfer-encoding");
    if (encoding != null && encoding.toLowerCase(Locale.ROOT).contains("chunked")) {
      return readChunked(input);
    }
    String length = headers.get("content-length");
    if (length == null) return new byte[0];
    long declared;
    try {
      declared = Long.parseLong(length.strip());
    } catch (NumberFormatException error) {
      throw new MalformedResponse();
    }
    if (declared < 0) throw new MalformedResponse();
    if (declared > MAX_RESPONSE_BYTES) throw new ResponseTooLarge();
    byte[] body = input.readNBytes((int) declared);
    if (body.length != declared) throw new MalformedResponse();
    return body;
  }

  /** 分块编码：边读边计数，超过上限立即失败而不是读完再判断。 */
  private static byte[] readChunked(InputStream input) throws IOException {
    ByteArrayOutputStream out = new ByteArrayOutputStream();
    while (true) {
      String sizeLine = readLine(input);
      if (sizeLine == null) throw new MalformedResponse();
      // 分块长度允许带扩展（;k=v），只取分号前一段。
      int semicolon = sizeLine.indexOf(';');
      String sizeText = (semicolon < 0 ? sizeLine : sizeLine.substring(0, semicolon)).strip();
      int size;
      try {
        size = Integer.parseInt(sizeText, 16);
      } catch (NumberFormatException error) {
        throw new MalformedResponse();
      }
      if (size < 0) throw new MalformedResponse();
      if (size == 0) {
        // 尾随的头（trailers）读到空行为止。
        while (true) {
          String trailer = readLine(input);
          if (trailer == null) throw new MalformedResponse();
          if (trailer.isEmpty()) return out.toByteArray();
        }
      }
      if (out.size() + size > MAX_RESPONSE_BYTES) throw new ResponseTooLarge();
      byte[] chunk = input.readNBytes(size);
      if (chunk.length != size) throw new MalformedResponse();
      out.write(chunk);
      // 每块之后必须跟一个 CRLF。
      String separator = readLine(input);
      if (separator == null || !separator.isEmpty()) throw new MalformedResponse();
    }
  }

  /** 读一行（到 CRLF 或 LF）；流已结束且没有任何内容时返回 null。 */
  private static String readLine(InputStream input) throws IOException {
    ByteArrayOutputStream line = new ByteArrayOutputStream();
    int read;
    boolean any = false;
    while ((read = input.read()) != -1) {
      any = true;
      if (read == '\n') break;
      if (read == '\r') continue;
      line.write(read);
      if (line.size() > MAX_HEADER_BYTES) throw new ResponseTooLarge();
    }
    if (!any) return null;
    return line.toString(StandardCharsets.ISO_8859_1);
  }
}
