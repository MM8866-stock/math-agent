/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/outbound/PinnedHttpsClient.java）。
 */
package com.mathagent.backend.integration.outbound;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLParameters;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;
import org.springframework.stereotype.Component;

/**
 * 出站 HTTPS 请求，**把连接钉在已准入的地址上**。
 *
 * <p>这是 SSRF 守卫的最后一环：{@link ProviderTargetResolver} 校验过的地址必须被真正使用。 若在这里重新解析主机名，两次解析之间 DNS
 * 可以变成内网地址（TOCTOU），前面的准入就白做了。 因此做法是：TCP 连到已校验的 IP，再用该 IP 之上的 socket 做 TLS，SNI 与证书校验仍用主机名。
 *
 * <p>响应限额与解析交给 {@link HttpResponseReader}；本类只管连接、写入与超时。
 */
@Component
public class PinnedHttpsClient {
  /** 请求体上限：64 KiB，与 Python 的 {@code _MAX_REQUEST_BYTES} 一致。 */
  public static final int MAX_REQUEST_BYTES = 64 * 1024;

  /** 出站请求。 */
  public record Request(String method, String path, Map<String, String> headers, byte[] body) {
    /** 无请求体的便捷构造。 */
    public static Request get(String path, Map<String, String> headers) {
      return new Request("GET", path, headers, new byte[0]);
    }
  }

  /** 出站失败：连接、握手或读写不成功。调用方按上游不可用处理，不能当成功。 */
  public static final class TransportFailure extends IOException {
    /** 统一消息，不回显地址与凭据。 */
    public TransportFailure(String message) {
      super(message);
    }
  }

  private final SSLContext sslContext;

  /** 使用平台默认 TLS 上下文。 */
  public PinnedHttpsClient() {
    try {
      this.sslContext = SSLContext.getDefault();
    } catch (GeneralSecurityException error) {
      throw new IllegalStateException("default TLS context is unavailable", error);
    }
  }

  /**
   * 向已准入的目标发一次请求并读出响应。
   *
   * <p>逐个尝试已校验的地址：某个地址连不上时换下一个，全部失败才算上游不可用。
   */
  public HttpResponseReader.Response send(ProviderTarget target, Request request, Duration timeout)
      throws IOException {
    byte[] payload = buildRequest(target, request);
    IOException last = null;
    for (String address : target.addresses()) {
      try (Socket socket = connect(address, target.port(), timeout);
          SSLSocket tls = handshake(socket, target.hostname(), target.port(), timeout)) {
        OutputStream out = tls.getOutputStream();
        out.write(payload);
        out.flush();
        InputStream in = tls.getInputStream();
        return HttpResponseReader.read(in);
      } catch (IOException error) {
        last = error;
      }
    }
    throw new TransportFailure(
        last == null ? "model provider target has no usable address" : last.getMessage());
  }

  /** 组装请求报文；请求体超限时直接失败，不发出去。 */
  static byte[] buildRequest(ProviderTarget target, Request request) throws IOException {
    if (request.body().length > MAX_REQUEST_BYTES) {
      throw new TransportFailure("model provider request exceeds the size limit");
    }
    StringBuilder head = new StringBuilder();
    head.append(request.method()).append(' ').append(request.path()).append(" HTTP/1.1\r\n");
    Map<String, String> headers = new LinkedHashMap<>();
    headers.put("Host", target.hostname());
    headers.put("Connection", "close");
    headers.put("Accept-Encoding", "identity");
    if (request.body().length > 0) {
      headers.put("Content-Length", String.valueOf(request.body().length));
    }
    for (Map.Entry<String, String> entry : request.headers().entrySet()) {
      headers.put(entry.getKey(), entry.getValue());
    }
    for (Map.Entry<String, String> entry : headers.entrySet()) {
      head.append(entry.getKey()).append(": ").append(entry.getValue()).append("\r\n");
    }
    head.append("\r\n");
    byte[] headBytes = head.toString().getBytes(StandardCharsets.ISO_8859_1);
    if (headBytes.length + request.body().length > MAX_REQUEST_BYTES) {
      throw new TransportFailure("model provider request exceeds the size limit");
    }
    byte[] payload = new byte[headBytes.length + request.body().length];
    System.arraycopy(headBytes, 0, payload, 0, headBytes.length);
    System.arraycopy(request.body(), 0, payload, headBytes.length, request.body().length);
    return payload;
  }

  /** TCP 连到已校验的地址；连不上即失败，不退回重新解析主机名。 */
  private static Socket connect(String address, int port, Duration timeout) throws IOException {
    Socket socket = new Socket();
    try {
      socket.connect(new InetSocketAddress(address, port), (int) timeout.toMillis());
      socket.setSoTimeout((int) timeout.toMillis());
      return socket;
    } catch (IOException error) {
      socket.close();
      throw error;
    }
  }

  /**
   * 在已连接的 socket 上做 TLS：SNI 与证书校验都用主机名，TCP 目标仍是已校验的 IP。
   *
   * <p>必须显式打开 HTTPS 端点识别 —— {@code createSocket(Socket, ...)} 默认**不校验主机名**， 漏了这一步等于接受任意证书。
   */
  private SSLSocket handshake(Socket socket, String hostname, int port, Duration timeout)
      throws IOException {
    SSLSocketFactory factory = sslContext.getSocketFactory();
    SSLSocket tls = (SSLSocket) factory.createSocket(socket, hostname, port, true);
    SSLParameters parameters = tls.getSSLParameters();
    parameters.setEndpointIdentificationAlgorithm("HTTPS");
    parameters.setServerNames(List.of(new javax.net.ssl.SNIHostName(hostname)));
    tls.setSSLParameters(parameters);
    tls.setSoTimeout((int) timeout.toMillis());
    tls.startHandshake();
    return tls;
  }

  /** 目标是否可用：供调用方在无网络时快速判断，不发起连接。 */
  public static boolean isUsable(ProviderTarget target) {
    return target != null && !target.addresses().isEmpty();
  }

  /** 供诊断：该目标会被连到哪些地址。 */
  public static String describe(ProviderTarget target) {
    return target.hostname().toLowerCase(Locale.ROOT)
        + " -> "
        + String.join(",", target.addresses());
  }
}
