/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/ModelBindingWriteQueries.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.util.List;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/** 模型绑定启停的写路径，对照 Python {@code set_model_binding_enabled}。 */
@Repository
public class ModelBindingWriteQueries {
  private final EntityManager em;

  /** 注入 JPA EntityManager；语句都在调用方事务内执行。 */
  public ModelBindingWriteQueries(EntityManager em) {
    this.em = em;
  }

  /** 加锁读出的绑定投影：版本、状态、用途与审计要用到的字段。 */
  public record BindingRow(
      UUID id,
      String purpose,
      UUID providerId,
      String modelName,
      int configVersion,
      String status,
      boolean enabled) {}

  /** 锁住绑定行；不存在返回 null。 */
  public BindingRow lockBinding(UUID bindingId) {
    Query query =
        em.createNativeQuery(
            "SELECT id, purpose, provider_id, model_name, config_version, status::text, is_enabled"
                + " FROM model_bindings WHERE id = :id FOR UPDATE");
    query.setParameter("id", bindingId);
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    return new BindingRow(
        (UUID) row[0],
        (String) row[1],
        (UUID) row[2],
        (String) row[3],
        ((Number) row[4]).intValue(),
        (String) row[5],
        (Boolean) row[6]);
  }

  /** 只改启停开关；**不动 status 也不递增版本** —— 与 Python 一致，配置仍是该用途的生效版本。 */
  public void setEnabled(UUID bindingId, boolean enabled, UUID updatedBy) {
    Query query =
        em.createNativeQuery(
            "UPDATE model_bindings SET is_enabled = :enabled, updated_by = :updatedBy,"
                + " updated_at = now() WHERE id = :id");
    query.setParameter("id", bindingId);
    query.setParameter("enabled", enabled);
    query.setParameter("updatedBy", updatedBy);
    query.executeUpdate();
  }

  /** 追加一条绑定启停审计；changes 与 evidence 都是已规范化的 JSON 文本。 */
  public void appendAudit(
      String action,
      UUID bindingId,
      UUID actorId,
      String actorRole,
      String changesJson,
      String evidenceJson) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO audit_events (id, entity_type, entity_id, action, actor_user_id,"
                + " actor_role, changes, evidence) VALUES (gen_random_uuid(), 'model_binding',"
                + " :entityId, :action, :actorId, :actorRole, CAST(:changes AS jsonb),"
                + " CAST(:evidence AS jsonb))");
    query.setParameter("entityId", bindingId);
    query.setParameter("action", action);
    query.setParameter("actorId", actorId);
    query.setParameter("actorRole", actorRole);
    query.setParameter("changes", changesJson);
    query.setParameter("evidence", evidenceJson);
    query.executeUpdate();
  }
}
