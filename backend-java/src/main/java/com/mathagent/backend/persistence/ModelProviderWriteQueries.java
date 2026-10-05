/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/ModelProviderWriteQueries.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/**
 * 模型提供方删除的写路径 SQL，对照 Python {@code delete_model_provider} 与 {@code _get_provider_for_update}。
 *
 * <p>先锁行再判定，顺序不能改：版本冲突与「还有绑定引用」都必须在锁内读，否则并发下会放行本应拒绝的删除。
 */
@Repository
public class ModelProviderWriteQueries {
  private final EntityManager em;

  /** 注入 JPA EntityManager；所有语句都在调用方事务内执行。 */
  public ModelProviderWriteQueries(EntityManager em) {
    this.em = em;
  }

  /** 加锁读出的提供方投影；审计用的可读字段一并带出，避免二次查询。 */
  public record ProviderRow(
      UUID id,
      int version,
      boolean enabled,
      String displayName,
      String providerType,
      String apiBaseUrl,
      String apiStyle,
      String connectionStatus,
      String apiKeyMask) {}

  /** 锁住提供方行；不存在返回 null。 */
  public ProviderRow lockProvider(UUID providerId) {
    Query query =
        em.createNativeQuery(
            "SELECT id, version, is_enabled, display_name, provider_type, api_base_url, api_style,"
                + " connection_status, api_key_mask FROM model_providers WHERE id = :id FOR UPDATE");
    query.setParameter("id", providerId);
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    return new ProviderRow(
        (UUID) row[0],
        ((Number) row[1]).intValue(),
        (Boolean) row[2],
        (String) row[3],
        (String) row[4],
        (String) row[5],
        (String) row[6],
        (String) row[7],
        (String) row[8]);
  }

  /** 引用该提供方的绑定用途，去重后按用途升序 —— 与 Python 的 {@code distinct().order_by()} 一致。 */
  public List<String> bindingPurposes(UUID providerId) {
    Query query =
        em.createNativeQuery(
            "SELECT DISTINCT purpose FROM model_bindings WHERE provider_id = :id ORDER BY purpose");
    query.setParameter("id", providerId);
    List<String> purposes = new ArrayList<>();
    for (Object row : query.getResultList()) purposes.add((String) row);
    return purposes;
  }

  /** 删除提供方行。 */
  public void deleteProvider(UUID providerId) {
    Query query = em.createNativeQuery("DELETE FROM model_providers WHERE id = :id");
    query.setParameter("id", providerId);
    query.executeUpdate();
  }

  /** 追加一条模型提供方审计；changes 为已规范化的 JSON 文本。 */
  public void appendAudit(
      String action, UUID providerId, UUID actorId, String actorRole, String changesJson) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO audit_events (id, entity_type, entity_id, action, actor_user_id,"
                + " actor_role, changes) VALUES (gen_random_uuid(), 'model_provider', :entityId,"
                + " :action, :actorId, :actorRole, CAST(:changes AS jsonb))");
    query.setParameter("entityId", providerId);
    query.setParameter("action", action);
    query.setParameter("actorId", actorId);
    query.setParameter("actorRole", actorRole);
    query.setParameter("changes", changesJson);
    query.executeUpdate();
  }
}
