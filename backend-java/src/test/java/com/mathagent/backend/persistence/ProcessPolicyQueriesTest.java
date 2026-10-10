/** 模块职责：流程 SQL 的参数绑定、列契约与时间投影测试；不宣称已执行 PostgreSQL。 */
package com.mathagent.backend.persistence;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;

class ProcessPolicyQueriesTest {
  final EntityManager em = mock(EntityManager.class);
  final Query query = mock(Query.class);
  final ProcessPolicyQueries policies = new ProcessPolicyQueries(em);
  final UUID id = UUID.randomUUID();

  ProcessPolicyQueriesTest() {
    when(em.createNativeQuery(anyString())).thenReturn(query);
    when(query.setParameter(anyString(), any())).thenReturn(query);
  }

  Object[] row(Object time) {
    return new Object[] {
      id, "question_layout", 4, "{\"max_input_chars\":200000}", "migration", time
    };
  }

  @Test
  void getBindsPurposeWithoutLocksOrWritesAndConvertsTimestamp() {
    var now = Instant.parse("2026-10-10T00:00:00Z");
    for (Object time :
        List.of(now, java.sql.Timestamp.from(now), OffsetDateTime.parse("2026-10-10T00:00:00Z"))) {
      when(query.getResultList()).thenReturn(List.<Object[]>of(row(time)));
      var result = policies.current("question_layout");
      assertEquals(now, result.createdAt().toInstant());
      assertEquals(200000, result.parameters().get("max_input_chars"));
    }
    verify(query, times(3)).setParameter("purpose", "question_layout");
    var sql = ArgumentCaptor.forClass(String.class);
    verify(em, times(3)).createNativeQuery(sql.capture());
    assertTrue(
        sql.getAllValues().stream()
            .allMatch(
                value ->
                    value.startsWith("SELECT ")
                        && value.contains("purpose = :purpose")
                        && !value.contains("FOR UPDATE")
                        && !value.contains("updated_at")));
    verify(query, never()).executeUpdate();
  }

  @Test
  void listAndLocksUseCurrentRowsAndParameterizedAdvisoryKey() {
    when(query.getResultList()).thenReturn(List.<Object[]>of(row(Instant.now())));
    assertEquals(1, policies.currentRows().size());
    policies.lockScope(6_210_040_001L);
    policies.lockCurrent("question_layout");
    var sql = ArgumentCaptor.forClass(String.class);
    verify(em, times(3)).createNativeQuery(sql.capture());
    assertTrue(sql.getAllValues().get(0).endsWith("WHERE is_current ORDER BY purpose"));
    assertEquals("SELECT pg_advisory_xact_lock(:key)", sql.getAllValues().get(1));
    assertTrue(sql.getAllValues().get(2).endsWith("FOR UPDATE"));
    verify(query).setParameter("key", 6_210_040_001L);
  }

  @Test
  void insertRetireAndAuditUseDeclaredSchemaAndBoundValues() throws Exception {
    when(query.getSingleResult()).thenReturn(row(Instant.now()));
    UUID actor = UUID.randomUUID();
    policies.retire(id);
    var result =
        policies.insert(
            "question_layout", 4, Map.of("max_input_chars", 200000), "migration", actor);
    assertEquals(id, result.id());
    policies.appendAudit(id, actor, "admin", "{}", "question_layout", 4);
    var sql = ArgumentCaptor.forClass(String.class);
    verify(em, times(3)).createNativeQuery(sql.capture());
    assertTrue(sql.getAllValues().get(0).contains("retired_at = now() WHERE id = :id"));
    assertTrue(sql.getAllValues().get(1).contains("created_by, created_at"));
    assertTrue(
        sql.getAllValues().get(1).contains("RETURNING id, purpose, version, parameters::text"));
    assertTrue(sql.getAllValues().get(2).contains("'process_policy.updated'"));
    assertTrue(
        sql.getAllValues().stream()
            .noneMatch(value -> value.contains("updated_at") || value.contains(actor.toString())));
    verify(query, times(2)).setParameter("actor", actor);
    verify(query).setParameter("source", "migration");
    verify(query).setParameter("parameters", "{\"max_input_chars\":200000}");
    var evidence = ArgumentCaptor.forClass(String.class);
    verify(query).setParameter(eq("evidence"), evidence.capture());
    assertEquals(
        new ObjectMapper().readTree("{\"purpose\":\"question_layout\",\"version\":4}"),
        new ObjectMapper().readTree(evidence.getValue()));
  }
}
