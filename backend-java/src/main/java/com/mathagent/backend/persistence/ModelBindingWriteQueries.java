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

  /** 取该用途的咨询锁，序列化并发建草稿 —— 与 Python 的 pg_advisory_xact_lock 一致。 */
  public void lockChatVersion(String purpose, long lockKey) {
    Query query = em.createNativeQuery("SELECT pg_advisory_xact_lock(:key)");
    query.setParameter("key", lockKey);
    query.getSingleResult();
  }

  /** 该用途现有的最大 config_version；没有绑定时返回 0。 */
  public int maxConfigVersion(String purpose) {
    Query query =
        em.createNativeQuery(
            "SELECT coalesce(max(config_version), 0) FROM model_bindings"
                + " WHERE purpose = :purpose");
    query.setParameter("purpose", purpose);
    return ((Number) query.getSingleResult()).intValue();
  }

  /** 该提供方当前版本的 revision id；没有则返回 null（Python 会据此回 409）。 */
  public UUID currentRevisionId(UUID providerId, int providerVersion) {
    Query query =
        em.createNativeQuery(
            "SELECT id FROM model_provider_revisions WHERE provider_id = :providerId"
                + " AND provider_version = :version LIMIT 1");
    query.setParameter("providerId", providerId);
    query.setParameter("version", providerVersion);
    List<?> rows = query.getResultList();
    return rows.isEmpty() ? null : (UUID) rows.get(0);
  }

  /** 该提供方下已配置的模型；不存在返回 null。 */
  public ModelProviderModelEntity configuredModel(UUID providerId, String modelId) {
    List<ModelProviderModelEntity> rows =
        em.createQuery(
                "SELECT m FROM ModelProviderModelEntity m WHERE m.providerId = :providerId"
                    + " AND m.modelId = :modelId",
                ModelProviderModelEntity.class)
            .setParameter("providerId", providerId)
            .setParameter("modelId", modelId)
            .getResultList();
    return rows.isEmpty() ? null : rows.get(0);
  }

  /** 新建一条草稿绑定。 */
  public void insertDraft(
      UUID bindingId,
      String purpose,
      UUID providerId,
      UUID providerRevisionId,
      String modelName,
      String parametersJson,
      int configVersion,
      UUID actorId) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO model_bindings (id, purpose, provider_id, provider_revision_id, model_name,"
                + " parameters, embedding_version, embedding_namespace_state, config_version,"
                + " is_enabled, status, vector_storage_state, created_by, updated_by, created_at,"
                + " updated_at) VALUES (:id, :purpose, :providerId, :revisionId, :modelName,"
                + " CAST(:parameters AS jsonb), :embeddingVersion, 'trusted', :configVersion, true,"
                + " 'draft', 'available', :actorId, :actorId, now(), now())");
    query.setParameter("id", bindingId);
    query.setParameter("purpose", purpose);
    query.setParameter("providerId", providerId);
    query.setParameter("revisionId", providerRevisionId);
    query.setParameter("modelName", modelName);
    query.setParameter("parameters", parametersJson);
    query.setParameter("embeddingVersion", "question-v1:binding:" + bindingId);
    query.setParameter("configVersion", configVersion);
    query.setParameter("actorId", actorId);
    query.executeUpdate();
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
