/**
 * 模块职责：Java
 * 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/persistence/PaperQueriesTest.java）。
 */
package com.mathagent.backend.persistence;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;

/** 用 Mockito 校验试卷查询拼出的 SQL 片段与绑定参数，不连数据库。 */
class PaperQueriesTest {
  private final EntityManager em = mock(EntityManager.class);
  private final Query count = mock(Query.class),
      rows = mock(Query.class),
      counts = mock(Query.class);
  private final PaperQueries queries = new PaperQueries(em);

  /** 准备三类原生查询的桩：总数、分页行、题数聚合。 */
  private void prepare() {
    when(em.createNativeQuery(startsWith("SELECT count(*)"))).thenReturn(count);
    when(em.createNativeQuery(startsWith("SELECT p.*"), eq(PaperEntity.class))).thenReturn(rows);
    when(em.createNativeQuery(startsWith("SELECT paper_id"))).thenReturn(counts);
    for (Query query : List.of(count, rows, counts)) {
      when(query.setParameter(anyString(), any())).thenReturn(query);
    }
    when(count.getSingleResult()).thenReturn(2L);
    when(rows.getResultList()).thenReturn(List.of());
  }

  @Test
  void filtersAndEscapesAreBoundAndOrderingIsStable() {
    prepare();
    var filters = new PaperFilters("\\%_", "", "", 2026, "", "", "", 2, 20);
    queries.list(filters);
    verify(count).setParameter("pattern", "%\\\\\\%\\_%");
    verify(rows).setParameter("source", "");
    verify(rows).setParameter("subject", "");
    verify(rows).setParameter("year", 2026);
    verify(rows).setParameter("grade", "");
    verify(rows).setParameter("region", "");
    verify(rows).setParameter("examType", "");
    verify(rows).setFirstResult(20);
    verify(rows).setMaxResults(20);
    var sql = ArgumentCaptor.forClass(String.class);
    verify(em).createNativeQuery(sql.capture(), eq(PaperEntity.class));
    assertTrue(sql.getValue().contains("p.current_result_job_id IS NOT NULL"));
    assertTrue(sql.getValue().contains("ORDER BY p.created_at DESC, p.id DESC"));
    assertTrue(sql.getValue().contains("ILIKE :pattern ESCAPE"));
    assertFalse(sql.getValue().contains("\\%_"));
  }

  @Test
  void oneGroupedCountQueryForAllRowsAndDetailDoesNotRequireCurrentJob() {
    prepare();
    var a = new PaperEntity();
    var b = new PaperEntity();
    a.id = UUID.randomUUID();
    b.id = UUID.randomUUID();
    when(rows.getResultList()).thenReturn(List.of(a, b));
    when(counts.getResultList())
        .thenReturn(java.util.Collections.singletonList(new Object[] {a.id, 3L}));
    var result = queries.list(new PaperFilters(null, null, null, null, null, null, null, 1, 20));
    assertEquals(3L, result.questionCounts().get(a.id));
    assertEquals(0L, result.questionCounts().get(b.id));
    verify(em, times(1)).createNativeQuery(startsWith("SELECT paper_id"));

    when(em.find(PaperEntity.class, a.id)).thenReturn(a);
    when(em.createNativeQuery(startsWith("SELECT count(id)"))).thenReturn(count);
    assertNotNull(queries.detail(a.id));
    verify(em).find(PaperEntity.class, a.id);
  }
}
