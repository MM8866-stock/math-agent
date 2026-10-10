/** 模块职责：流程策略追加版本的持久层；表结构与初始化仅由 Alembic 管理。 */
package com.mathagent.backend.persistence;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.stereotype.Repository;

@Repository
public class ProcessPolicyQueries {
  private static final ObjectMapper JSON = new ObjectMapper();
  private static final String COLUMNS =
      "id, purpose, version, parameters::text, initialization_source, created_at";
  private final EntityManager em;

  public record Current(
      UUID id,
      String purpose,
      int version,
      Map<String, Object> parameters,
      String initializationSource,
      OffsetDateTime createdAt) {}

  public ProcessPolicyQueries(EntityManager em) {
    this.em = em;
  }

  public List<Current> currentRows() {
    List<?> rows =
        em.createNativeQuery(
                "SELECT " + COLUMNS + " FROM process_policies WHERE is_current ORDER BY purpose")
            .getResultList();
    return rows.stream().map(row -> project((Object[]) row)).toList();
  }

  public Current current(String purpose) {
    return current(purpose, false);
  }

  public Current lockCurrent(String purpose) {
    return current(purpose, true);
  }

  private Current current(String purpose, boolean lock) {
    List<?> rows =
        em.createNativeQuery(
                "SELECT "
                    + COLUMNS
                    + " FROM process_policies WHERE purpose = :purpose AND is_current"
                    + (lock ? " FOR UPDATE" : ""))
            .setParameter("purpose", purpose)
            .getResultList();
    return rows.isEmpty() ? null : project((Object[]) rows.getFirst());
  }

  /** 锁号由 Python CHAT_CHANNEL_PURPOSES 顺序决定；先咨询锁再当前行锁，防止退休后的空读。 */
  public void lockScope(long key) {
    em.createNativeQuery("SELECT pg_advisory_xact_lock(:key)")
        .setParameter("key", key)
        .getSingleResult();
  }

  public void retire(UUID id) {
    em.createNativeQuery(
            "UPDATE process_policies SET is_current = false, retired_at = now() WHERE id = :id")
        .setParameter("id", id)
        .executeUpdate();
  }

  public Current insert(
      String purpose,
      int version,
      Map<String, Object> parameters,
      String initializationSource,
      UUID createdBy) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO process_policies (id, purpose, version, parameters, is_current,"
                + " initialization_source, created_by, created_at) VALUES (:id, :purpose, :version,"
                + " CAST(:parameters AS jsonb), true, :source, :actor, now()) RETURNING "
                + COLUMNS);
    query.setParameter("id", UUID.randomUUID());
    query.setParameter("purpose", purpose);
    query.setParameter("version", version);
    query.setParameter("parameters", json(parameters));
    query.setParameter("source", initializationSource);
    query.setParameter("actor", createdBy);
    return project((Object[]) query.getSingleResult());
  }

  public void appendAudit(
      UUID id, UUID actorId, String actorRole, String changesJson, String purpose, int version) {
    em.createNativeQuery(
            "INSERT INTO audit_events (id, entity_type, entity_id, action, actor_user_id,"
                + " actor_role, changes, evidence) VALUES (:id, 'process_policy', :entity, 'process_policy.updated',"
                + " :actor, :role, CAST(:changes AS jsonb), CAST(:evidence AS jsonb))")
        .setParameter("id", UUID.randomUUID())
        .setParameter("entity", id)
        .setParameter("actor", actorId)
        .setParameter("role", actorRole)
        .setParameter("changes", changesJson)
        .setParameter("evidence", json(Map.of("purpose", purpose, "version", version)))
        .executeUpdate();
  }

  private static Current project(Object[] row) {
    try {
      Map<String, Object> parameters = JSON.readValue((String) row[3], new TypeReference<>() {});
      return new Current(
          (UUID) row[0],
          (String) row[1],
          ((Number) row[2]).intValue(),
          parameters,
          (String) row[4],
          timestamp(row[5]));
    } catch (JsonProcessingException error) {
      throw new IllegalStateException("Invalid process policy JSON");
    }
  }

  private static OffsetDateTime timestamp(Object value) {
    if (value instanceof OffsetDateTime date) return date;
    if (value instanceof Instant date) return date.atOffset(ZoneOffset.UTC);
    if (value instanceof java.sql.Timestamp date) return date.toInstant().atOffset(ZoneOffset.UTC);
    throw new IllegalStateException("Invalid process policy timestamp");
  }

  private static String json(Object value) {
    try {
      return JSON.writeValueAsString(value);
    } catch (JsonProcessingException error) {
      throw new IllegalStateException("Cannot encode process policy");
    }
  }
}
