package com.mathagent.backend.integration.python;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * 隔离 java 容器内的真实 Python RPC 进程：真实 TCP + 真实 JWT + 真实查询。
 *
 * <p>故障模式只影响该进程的响应；测试 finally 必须放闸（写释放文件）并停止进程。
 */
final class RpcTestServer implements AutoCloseable {
  static final String BIND = "127.0.0.1:18004";
  private static final ObjectMapper JSON = new ObjectMapper();
  private static final Pattern RUN_ID = Pattern.compile("mathagent-test-[a-f0-9]{12}");
  private static final List<String> RELEASES =
      List.of("after_auth", "before_query", "before_encode");
  private final Path directory;
  private final String runId;
  private final String password;
  private final String jwtSecret;
  private Process process;
  private Path log;

  /** 启动真实 Python RPC 参考进程并等待就绪；故障模式由 mode 文件在运行中切换。 */
  RpcTestServer(String fault) throws Exception {
    Path grant = Path.of(System.getenv("ISOLATED_POSTGRES_GRANT"));
    JsonNode document = JSON.readTree(Files.readAllBytes(grant));
    runId = document.get("run_id").asText();
    // RPC 参考进程代表生产 app 行为，用可锁的应用账号；只读账号只留给 IT 自身验证。
    password = document.get("application_password").asText();
    jwtSecret = System.getenv("JWT_SECRET");
    if (!RUN_ID.matcher(runId).matches()
        || !password.matches("[a-f0-9]{64}")
        || jwtSecret == null
        || !jwtSecret.matches("[a-f0-9]{64}")) {
      throw new IllegalStateException("RPC_IT_CREDENTIALS_REQUIRED");
    }
    directory = grant.getParent().resolve("rpc-faults");
    Files.createDirectories(directory);
    log = directory.resolve("rpc-" + fault.isEmpty() + "-" + fault + ".log");
    Map<String, String> payload =
        Map.of(
            "run_id", runId,
            "password", password,
            "jwt_secret", jwtSecret,
            "bind", BIND,
            "fault", fault,
            "fault_dir", directory.toString());
    ProcessBuilder builder =
        new ProcessBuilder(
            "/usr/local/bin/python",
            "-I",
            "-B",
            "/workspace/tools/migration_parity/test_java_rpc.py");
    builder.directory(Path.of("/workspace").toFile());
    builder.redirectErrorStream(true);
    builder.redirectOutput(log.toFile());
    process = builder.start();
    try (var input = process.getOutputStream()) {
      input.write(JSON.writeValueAsBytes(payload));
    }
    long deadline = System.nanoTime() + Duration.ofSeconds(40).toNanos();
    while (System.nanoTime() < deadline) {
      if (!process.isAlive()) {
        throw new IllegalStateException("RPC_IT_SERVER_EXITED " + tail());
      }
      if (Files.exists(log) && Files.readString(log).contains("RPC_READY")) {
        return;
      }
      Thread.sleep(100);
    }
    throw new IllegalStateException("RPC_IT_SERVER_TIMEOUT " + tail());
  }

  private String tail() {
    try {
      String text = Files.readString(log);
      return text.length() <= 400 ? text : text.substring(text.length() - 400);
    } catch (IOException error) {
      return "no-log";
    }
  }

  /** 故障文件所在目录，供测试写入释放文件与 mode 文件。 */
  Path directory() {
    return directory;
  }

  /** 读取事件文件（有界）；事件由 Python 侧故障开关写出。 */
  List<String> events() {
    Path path = directory.resolve("events.jsonl");
    if (!Files.exists(path)) {
      return List.of();
    }
    try {
      List<String> lines = new ArrayList<>(Files.readAllLines(path, StandardCharsets.UTF_8));
      return lines.size() <= 4000 ? lines : lines.subList(lines.size() - 4000, lines.size());
    } catch (IOException error) {
      return List.of();
    }
  }

  /** 统计出现指定事件的次数（按 JSON 字符串精确匹配）。 */
  int count(String event) {
    return countPrefix("\"" + event + "\"");
  }

  /** 统计包含指定片段的事件行数。 */
  int countPrefix(String needle) {
    int total = 0;
    for (String line : events()) {
      if (line.contains(needle)) {
        total++;
      }
    }
    return total;
  }

  /**
   * 切换本进程的故障模式（mode 文件优先于启动时的环境变量）。
   *
   * <p>必须先删除上一次的释放文件，否则暂停点会立刻通过；mode 文件不存在时回落到环境变量。
   */
  void fault(String mode) throws IOException {
    for (String point : RELEASES) {
      Files.deleteIfExists(directory.resolve(point + ".release"));
    }
    Files.deleteIfExists(directory.resolve("mode"));
    Files.write(directory.resolve("mode"), mode.getBytes(StandardCharsets.UTF_8));
  }

  /** 清除故障模式并放闸，把服务恢复为正常状态。 */
  void clearFault() {
    try {
      Files.deleteIfExists(directory.resolve("mode"));
    } catch (IOException ignored) {
      // 删除失败会让 mode 文件继续生效，后续断言会失败而不是假通过。
    }
    releaseAll();
  }

  /** 等待指定事件出现（最长 15 秒），返回是否出现。 */
  boolean await(String event, long millis) throws InterruptedException {
    long deadline = System.nanoTime() + Duration.ofMillis(millis).toNanos();
    while (System.nanoTime() < deadline) {
      if (count(event) > 0) {
        return true;
      }
      Thread.sleep(100);
    }
    return count(event) > 0;
  }

  /** finally 放闸：写释放文件，让暂停中的真实服务可以退出。 */
  void releaseAll() {
    for (String point : RELEASES) {
      try {
        Files.write(
            directory.resolve(point + ".release"),
            new byte[] {0x31},
            StandardOpenOption.CREATE,
            StandardOpenOption.TRUNCATE_EXISTING);
      } catch (IOException ignored) {
        // 放闸失败仍由进程终止兜底。
      }
    }
  }

  /** 先放闸再终止进程，必要时强制结束，避免测试挂起。 */
  void stop() {
    releaseAll();
    if (process != null && process.isAlive()) {
      process.destroy();
      try {
        if (!process.waitFor(5, java.util.concurrent.TimeUnit.SECONDS)) {
          process.destroyForcibly();
          process.waitFor(5, java.util.concurrent.TimeUnit.SECONDS);
        }
      } catch (InterruptedException error) {
        Thread.currentThread().interrupt();
        process.destroyForcibly();
      }
    }
  }

  /** 实现 AutoCloseable：等价于 stop。 */
  @Override
  public void close() {
    stop();
  }
}
