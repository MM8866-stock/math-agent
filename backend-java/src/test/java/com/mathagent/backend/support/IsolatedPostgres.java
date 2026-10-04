package com.mathagent.backend.support;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermission;
import java.sql.Connection;
import java.sql.DriverManager;
import java.util.Set;

/** Private container grant only. Missing configuration fails before loading a JDBC driver. */
public final class IsolatedPostgres {
  private final JsonNode grant;

  /** 从环境变量 ISOLATED_POSTGRES_GRANT 读取授权文件路径。 */
  public IsolatedPostgres() throws Exception {
    this(System.getenv("ISOLATED_POSTGRES_GRANT"));
  }

  /** 按授权文件路径构造；路径、权限或字段格式不符时直接拒绝。 */
  public IsolatedPostgres(String filename) throws Exception {
    if (filename == null
        || !filename.matches("/tmp/java-it-[a-zA-Z0-9_-]+/grant.json")
        || !Files.isRegularFile(Path.of("/.dockerenv"))) {
      throw new IllegalStateException("ISOLATED_POSTGRES_GRANT_REQUIRED");
    }
    Path path = Path.of(filename);
    if (Files.isSymbolicLink(path)
        || Files.isSymbolicLink(path.getParent())
        || Files.size(path) > 65536
        || !Files.getPosixFilePermissions(path)
            .equals(Set.of(PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE))) {
      throw new IllegalStateException("ISOLATED_POSTGRES_GRANT_REQUIRED");
    }
    grant = new ObjectMapper().readTree(Files.readAllBytes(path));
    if (grant.size() != 9
        || !value("run_id").matches("mathagent-test-[a-f0-9]{12}")
        || !value("jdbc").equals("jdbc:postgresql://pg:5432/questionbank_java_test")
        || !value("user").equals("test_java_read")
        || !value("password").matches("[a-f0-9]{64}")
        || !value("application_user").equals("test_java_app")
        || !value("application_password").matches("[a-f0-9]{64}")
        || !value("head").matches("[a-zA-Z0-9_]+")
        || !value("build_sha").matches("[a-f0-9]{40}")
        || !value("jar_sha256").matches("[a-f0-9]{64}")) {
      throw new IllegalStateException("ISOLATED_POSTGRES_GRANT_REQUIRED");
    }
  }

  /** 读取授权文件中的文本字段；缺失或非文本都视为授权不可用。 */
  public String value(String key) {
    JsonNode node = grant.get(key);
    if (node == null || !node.isTextual())
      throw new IllegalStateException("ISOLATED_POSTGRES_GRANT_REQUIRED");
    return node.asText();
  }

  /** 打开只读验证连接，并先核对库名、账号与 alembic head 是否与授权一致。 */
  public Connection connect() throws Exception {
    Connection connection =
        DriverManager.getConnection(value("jdbc"), value("user"), value("password"));
    try (var statement = connection.createStatement();
        var rows =
            statement.executeQuery(
                "SELECT current_database(),current_user,version_num FROM public.alembic_version")) {
      if (!rows.next()
          || !rows.getString(1).equals("questionbank_java_test")
          || !rows.getString(2).equals("test_java_read")
          || !rows.getString(3).equals(value("head"))
          || rows.next()) throw new IllegalStateException("ISOLATED_POSTGRES_IDENTITY_REFUSED");
    } catch (Exception error) {
      connection.close();
      throw error;
    }
    return connection;
  }
}
