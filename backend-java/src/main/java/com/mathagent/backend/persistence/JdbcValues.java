/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/JdbcValues.java）。
 */
package com.mathagent.backend.persistence;

import java.sql.Timestamp;
import java.time.Instant;
import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;

/**
 * 原生标量查询的取值适配。
 *
 * <p>Hibernate 对 {@code timestamptz} 的标量结果可能给出 {@link OffsetDateTime} 或 {@link Timestamp}，取决于 JDBC
 * 驱动与类型解析； 这里按实际类型归一为 UTC 的 {@link OffsetDateTime}，避免把驱动细节泄露成 500。
 */
final class JdbcValues {
  private JdbcValues() {}

  /** 把原生查询返回的时间标量归一为 UTC 的 OffsetDateTime；null 原样返回。 */
  static OffsetDateTime timestamp(Object value) {
    if (value == null) return null;
    if (value instanceof OffsetDateTime offset) return offset;
    if (value instanceof Timestamp timestamp) {
      return timestamp.toInstant().atOffset(ZoneOffset.UTC);
    }
    if (value instanceof Instant instant) return instant.atOffset(ZoneOffset.UTC);
    if (value instanceof LocalDateTime local) return local.atOffset(ZoneOffset.UTC);
    throw new IllegalStateException("UNEXPECTED_TIMESTAMP");
  }
}
