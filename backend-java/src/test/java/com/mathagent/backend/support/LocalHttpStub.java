package com.mathagent.backend.support;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * 本机模型替身：绑定 {@code 127.0.0.1} 的临时端口，用真实 TCP 收发并逐次记录请求。
 *
 * <p>隔离 runtime 里 Java 应用进程与 IT 同处一个网络命名空间，因此这里起的替身既对本 JVM 可见， 也对 127.0.0.1 上的应用可见 ——
 * 用它代替真实外部提供方，不依赖日常宿主服务或外网。
 *
 * <p>替身只回**虚构**数据（假模型名、假向量），并且可精确计请求次数与读取请求头，用于验证出站确实 打到了预期的路径、带了预期的 Host 与凭据。
 */
public final class LocalHttpStub implements AutoCloseable {
  /** 一次收到的请求：方法、路径、Host 与全部请求头（名字按小写匹配）。 */
  public record Recorded(String method, String path, Map<String, String> headers) {
    /** 请求头的值，名字按小写匹配；缺失返回 null。 */
    public String header(String name) {
      return headers.get(name.toLowerCase(Locale.ROOT));
    }
  }

  /** 单次响应脚本：由调用方决定状态码与响应体。 */
  public interface Responder {
    /** 写出一次响应；实现负责发送状态码、响应体并关闭交换。 */
    void respond(HttpExchange exchange) throws IOException;
  }

  private final HttpServer server;
  private final List<Recorded> requests = new CopyOnWriteArrayList<>();
  private final AtomicInteger count = new AtomicInteger();
  private volatile Responder responder;

  /** 在 {@code 127.0.0.1} 的临时端口起一个替身；默认回 200 空 JSON 对象。 */
  public LocalHttpStub() throws IOException {
    this.responder = json(200, "{}");
    this.server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
    this.server.createContext("/", this::handle);
    // 单线程守护执行器：测试结束即释放，不阻塞 JVM 退出。
    this.server.setExecutor(
        Executors.newCachedThreadPool(
            runnable -> {
              Thread thread = new Thread(runnable, "local-http-stub");
              thread.setDaemon(true);
              return thread;
            }));
    this.server.start();
  }

  /** 替身实际绑定的端口（临时端口，由系统分配）。 */
  public int port() {
    return server.getAddress().getPort();
  }

  /** 该端口上的一个 http URL；{@code path} 需自带前导斜杠。 */
  public String url(String path) {
    return "http://127.0.0.1:" + port() + path;
  }

  /** 设置固定响应：状态码与响应体（UTF-8，带 JSON 内容类型）。 */
  public void respondJson(int status, String body) {
    this.responder = json(status, body);
  }

  /** 设置任意响应脚本，用于需要自定义头或多形态响应的场景。 */
  public void respond(Responder next) {
    this.responder = next;
  }

  /** 收到的请求数。 */
  public int count() {
    return count.get();
  }

  /** 按接收顺序的全部请求快照。 */
  public List<Recorded> requests() {
    return List.copyOf(requests);
  }

  /** 最后一次请求；一个都没收到时返回 null。 */
  public Recorded last() {
    return requests.isEmpty() ? null : requests.get(requests.size() - 1);
  }

  /** 清空请求记录，便于按用例分段计数。 */
  public void reset() {
    requests.clear();
    count.set(0);
  }

  private void handle(HttpExchange exchange) throws IOException {
    Map<String, String> headers = new LinkedHashMap<>();
    exchange
        .getRequestHeaders()
        .forEach(
            (name, values) -> headers.put(name.toLowerCase(Locale.ROOT), String.join(",", values)));
    // 读完请求体再记录：客户端在写完请求后才会读到响应，不读会让某些连接停在半开。
    try (InputStream body = exchange.getRequestBody()) {
      body.readAllBytes();
    }
    requests.add(
        new Recorded(exchange.getRequestMethod(), exchange.getRequestURI().getPath(), headers));
    count.incrementAndGet();
    responder.respond(exchange);
  }

  /** 固定状态码 + 响应体的脚本。 */
  public static Responder json(int status, String body) {
    return exchange -> {
      byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
      exchange.getResponseHeaders().add("Content-Type", "application/json");
      exchange.sendResponseHeaders(status, bytes.length);
      try (var out = exchange.getResponseBody()) {
        out.write(bytes);
      }
    };
  }

  /** 关掉替身并释放端口。 */
  @Override
  public void close() {
    server.stop(0);
  }
}
