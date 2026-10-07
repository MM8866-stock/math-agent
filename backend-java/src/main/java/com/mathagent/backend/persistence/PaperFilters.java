/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/PaperFilters.java）。
 */
package com.mathagent.backend.persistence;

import java.math.BigInteger;

/** 试卷列表过滤条件，与 GET /api/v1/papers 的查询参数一一对应；空值表示不过滤。 */
public record PaperFilters(
    String q,
    String subject,
    String grade,
    Integer examYear,
    String region,
    String examType,
    String source,
    BigInteger page,
    int pageSize) {
  /** 以 long 页码构造的便捷重载，内部转成 BigInteger 以保留 Python 的任意精度页码。 */
  public PaperFilters(
      String q,
      String subject,
      String grade,
      Integer examYear,
      String region,
      String examType,
      String source,
      long page,
      int pageSize) {
    this(q, subject, grade, examYear, region, examType, source, BigInteger.valueOf(page), pageSize);
  }
}
