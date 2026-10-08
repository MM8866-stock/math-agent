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
 * 出站模型请求，**把连接钉在已准入的地址上**。
 *
 * <p>这是 SSRF 守卫的最后一环：{@link ProviderTargetResolver} 校验过的地址必须被真正使用。 若在这里重新解析主机名，两次解析之间 DNS
 * 可以变成内网地址（TOCTOU），前面的准入就白做了。 因此做法是：TCP 连到已校验的 IP，HTTPS 再在该 socket 之上做 TLS，SNI 与证书校验仍用主机名。
 *
 * <p><b>明文与 TLS 按 scheme 分流</b>：2026-10-06 起 {@code normalizePublicUrl} 放行 {@code http}，自建模型服务普遍就是
 * http + 私网地址。对 http 目标必须走明文 socket —— 无条件握手会让每一次请求都失败在 TLS 上（这不是「探测失败」，而是根本发不出去）。 分流只按规范化 URL 里的
 * scheme，不引入任何信任放宽：https 仍用标准信任库、SNI 与 HTTPS 端点识别，绝不信任所有证书。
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
   * <p>逐个尝试已校验的地址：某个地址连不上时换下一个，全部失败才算上游不可用。 scheme 决定用明文还是 TLS，见类注释。
   */
  public HttpResponseReader.Response send(ProviderTarget target, Request request, Duration timeout)
      throws IOException {
    byte[] payload = buildRequest(target, request);
    boolean tls = !"http".equals(schemeOf(target.apiUrl()));
    IOException last = null;
    for (String address : target.addresses()) {
      try (Socket socket = connect(address, target.port(), timeout)) {
        if (tls) {
          try (SSLSocket secure = handshake(socket, target.hostname(), target.port(), timeout)) {
            return exchange(secure, payload);
          }
        }
        return exchange(socket, payload);
      } catch (IOException error) {
        last = error;
      }
    }
    throw new TransportFailure(
        last == null ? "model provider target has no usable address" : last.getMessage());
  }

  /**
   * 把操作路径拼到目标地址的基础路径之后，与 Python 的 {@code f"{target.api_url}{request_path}"} 同结果。
   *
   * <p><b>基础路径必须保留</b>：提供方地址常带 {@code /v1} 之类的 base path（自建 OpenAI 兼容服务几乎都是 {@code
   * http://host:port/v1}）。{@code normalizePublicUrl} 已经把它原样保留下来，这里若只发操作路径， 请求就会打到 {@code /models}
   * 而不是 {@code /v1/models}，上游一律 404 —— 而失败又被上层收敛成 {@code status=failed}，表面像「连不上」。
   *
   * <p>拼接规则与 Python 的字符串相加一致：{@code api_url} 已被 {@code normalizeBasePath} 去掉末尾斜杠
   * （根路径是空串），操作路径自带前导斜杠，直接相接即可，不做去重、不改写操作路径。
   *
   * <p>这是出站层的唯一入口：所有调用者都走这里，避免有的地方拼、有的地方不拼。
   */
  public static String operationPath(ProviderTarget target, String requestPath) {
    return target.apiUrl() + requestPath;
  }

  /** 在已连接的 socket 上写请求并读响应。 */
  private static HttpResponseReader.Response exchange(Socket socket, byte[] payload)
      throws IOException {
    OutputStream out = socket.getOutputStream();
    out.write(payload);
    out.flush();
    InputStream in = socket.getInputStream();
    return HttpResponseReader.read(in);
  }

  /** 从规范化地址里取 scheme；缺失时按 https（与 {@link ProviderTargetResolver} 的端口默认一致）。 */
  static String schemeOf(String apiUrl) {
    int end = apiUrl == null ? -1 : apiUrl.indexOf("://");
    return end > 0 ? apiUrl.substring(0, end).toLowerCase(Locale.ROOT) : "https";
  }

  /**
   * Host 头，与 Python 侧 httpx 的 {@code URL.netloc} 逐字一致：非默认端口才带 {@code :port}，IPv6 主机带方括号。
   *
   * <p>不带端口时不能补默认端口 —— httpx 的 netloc 在默认端口上就是裸主机名，补上会让两侧的 Host 对不上。
   */
  static String hostHeader(ProviderTarget target) {
    String authority =
        target.hostname().contains(":") ? "[" + target.hostname() + "]" : target.hostname();
    int defaultPort = "http".equals(schemeOf(target.apiUrl())) ? 80 : 443;
    return target.port() == defaultPort ? authority : authority + ":" + target.port();
  }

  /** 组装请求报文；请求体超限时直接失败，不发出去。 */
  static byte[] buildRequest(ProviderTarget target, Request request) throws IOException {
    if (request.body().length > MAX_REQUEST_BYTES) {
      throw new TransportFailure("model provider request exceeds the size limit");
    }
    StringBuilder head = new StringBuilder();
    head.append(request.method()).append(' ').append(request.path()).append(" HTTP/1.1\r\n");
    Map<String, String> headers = new LinkedHashMap<>();
    headers.put("Host", hostHeader(target));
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
