package com.mathagent.backend.api;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.BackendApplication;
import com.sun.net.httpserver.HttpServer;
import jakarta.annotation.PreDestroy;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.sql.DriverManager;
import java.util.HexFormat;
import java.util.Map;
import java.util.Properties;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.boot.system.ApplicationHome;
import org.springframework.stereotype.Component;

/** Private loopback control listener, NOT a business MVC endpoint or security-chain exception. */
@Component
@ConditionalOnProperty(name = "isolated.identity.enabled", havingValue = "true")
public final class RuntimeIdentityController {
  private final HttpServer server;

  /** 校验运行身份后启动回环控制监听；身份不匹配或缺少构建信息时启动即失败。 */
  public RuntimeIdentityController(
      @Value("${JAVA_DATABASE_URL}") String url,
      @Value("${JAVA_DATABASE_USER}") String user,
      @Value("${JAVA_DATABASE_PASSWORD}") String password)
      throws Exception {
    // parity 与隔离 IT 一样：应用连接用生产等价的可锁账号，只读账号只留给验证/读回连接。
    boolean parity =
        url.equals("jdbc:postgresql://db:5432/questionbank_parity")
            && user.equals("parity_java_app");
    String database = parity ? "questionbank_parity" : "questionbank_java_test";
    boolean isolated =
        url.equals("jdbc:postgresql://pg:5432/questionbank_java_test")
            && user.equals("test_java_app");
    if (!parity && !isolated) {
      throw new IllegalStateException("ISOLATED_IDENTITY_REFUSED");
    }
    var source = new ApplicationHome(BackendApplication.class).getSource();
    if (source == null || !source.isFile() || !source.getName().endsWith(".jar")) {
      throw new IllegalStateException("ISOLATED_JAR_REQUIRED");
    }
    String jar =
        HexFormat.of()
            .formatHex(
                MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(source.toPath())));
    var properties = new Properties();
    try (var input = getClass().getResourceAsStream("/isolated-build.properties")) {
      if (input == null) throw new IllegalStateException("ISOLATED_BUILD_REQUIRED");
      properties.load(input);
    }
    String build = properties.getProperty("build_sha", "");
    if (!build.matches("[a-f0-9]{40}") || build.equals("0".repeat(40))) {
      throw new IllegalStateException("ISOLATED_BUILD_REQUIRED");
    }
    // 仅绑定回环地址的固定端口，供 runner 读取本次运行的身份。
    server = HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 18002), 0);
    server.createContext(
        "/runtime-identity",
        exchange -> {
          try (exchange) {
            if (!exchange.getRequestMethod().equals("GET")
                || !exchange.getRequestURI().toString().equals("/runtime-identity")) {
              exchange.sendResponseHeaders(404, -1);
              return;
            }
            try (var connection = DriverManager.getConnection(url, user, password);
                var statement = connection.createStatement();
                var rows =
                    statement.executeQuery(
                        "SELECT current_database(), current_user, version_num FROM public.alembic_version")) {
              if (!rows.next()
                  || !rows.getString(1).equals(database)
                  || !rows.getString(2).equals(user)) throw new IllegalStateException();
              String head = rows.getString(3);
              if (rows.next()) throw new IllegalStateException();
              byte[] body =
                  new ObjectMapper()
                      .writeValueAsBytes(
                          Map.of(
                              "language",
                              "java",
                              "build_sha",
                              build,
                              "jar_sha256",
                              jar,
                              "schema_head",
                              head,
                              "role",
                              "candidate",
                              "auth_bypass",
                              false));
              exchange.getResponseHeaders().set("Content-Type", "application/json");
              exchange.sendResponseHeaders(200, body.length);
              exchange.getResponseBody().write(body);
            } catch (Exception refused) {
              exchange.sendResponseHeaders(503, -1);
            }
          }
        });
    server.start();
  }

  /** 随容器关闭停止回环监听；只释放本地端口，不触碰数据库。 */
  @PreDestroy
  void close() {
    server.stop(0);
  }
}
