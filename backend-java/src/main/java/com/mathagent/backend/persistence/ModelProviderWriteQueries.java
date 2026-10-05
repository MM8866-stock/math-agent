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

  /** 加锁读出的提供方投影；审计与 revision 快照要用的字段一并带出，避免二次查询。 */
  public record ProviderRow(
      UUID id,
      int version,
      boolean enabled,
      String displayName,
      String providerType,
      String apiBaseUrl,
      String apiStyle,
      String connectionStatus,
      String apiKeyMask,
      byte[] headersCiphertext,
      byte[] apiKeyCiphertext) {}

  /** 锁住提供方行；不存在返回 null。 */
  public ProviderRow lockProvider(UUID providerId) {
    Query query =
        em.createNativeQuery(
            "SELECT id, version, is_enabled, display_name, provider_type, api_base_url, api_style,"
                + " connection_status, api_key_mask, headers_ciphertext, api_key_ciphertext"
                + " FROM model_providers WHERE id = :id FOR UPDATE");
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
        (String) row[8],
        (byte[]) row[9],
        (byte[]) row[10]);
  }

  /**
   * 引用该提供方的绑定用途，去重后按用途升序 —— 与 Python 的 {@code distinct().order_by()} 一致。
   *
   * @param statuses 非空时只统计这些状态的绑定；删除要求「一条都没有」，停用只挡受保护状态
   */
  public List<String> bindingPurposes(UUID providerId, List<String> statuses) {
    StringBuilder sql =
        new StringBuilder("SELECT DISTINCT purpose FROM model_bindings WHERE provider_id = :id");
    if (statuses != null && !statuses.isEmpty()) {
      StringBuilder markers = new StringBuilder();
      for (int index = 0; index < statuses.size(); index++) {
        if (index > 0) markers.append(',');
        markers.append(":status").append(index);
      }
      sql.append(" AND status::text IN (").append(markers).append(')');
    }
    sql.append(" ORDER BY purpose");
    Query query = em.createNativeQuery(sql.toString());
    query.setParameter("id", providerId);
    if (statuses != null) {
      for (int index = 0; index < statuses.size(); index++) {
        query.setParameter("status" + index, statuses.get(index));
      }
    }
    List<String> purposes = new ArrayList<>();
    for (Object row : query.getResultList()) purposes.add((String) row);
    return purposes;
  }

  /** 停用：置 is_enabled=false 并递增版本（Python 的 version_id_col 会自动 +1）。 */
  public void disable(UUID providerId, UUID updatedBy) {
    Query query =
        em.createNativeQuery(
            "UPDATE model_providers SET is_enabled = false, updated_by = :updatedBy,"
                + " version = version + 1, updated_at = now() WHERE id = :id");
    query.setParameter("id", providerId);
    query.setParameter("updatedBy", updatedBy);
    query.executeUpdate();
  }

  /** 用当前密钥重写该提供方的密钥密文（轮换）。 */
  public void rewrapSecret(UUID providerId, byte[] ciphertext) {
    Query query =
        em.createNativeQuery(
            "UPDATE model_providers SET api_key_ciphertext = :value WHERE id = :id");
    query.setParameter("id", providerId);
    query.setParameter("value", ciphertext);
    query.executeUpdate();
  }

  /** 该提供方全部历史 revision 的 id 与密钥密文，用于按需轮换。 */
  public List<Object[]> revisionSecrets(UUID providerId) {
    Query query =
        em.createNativeQuery(
            "SELECT id, api_key_ciphertext FROM model_provider_revisions WHERE provider_id = :id"
                + " ORDER BY id");
    query.setParameter("id", providerId);
    List<Object[]> rows = new ArrayList<>();
    for (Object raw : query.getResultList()) {
      Object[] row = (Object[]) raw;
      rows.add(new Object[] {(UUID) row[0], (byte[]) row[1]});
    }
    return rows;
  }

  /** 重写某条 revision 的密钥密文（轮换）。 */
  public void rewrapRevisionSecret(UUID revisionId, byte[] ciphertext) {
    Query query =
        em.createNativeQuery(
            "UPDATE model_provider_revisions SET api_key_ciphertext = :value WHERE id = :id");
    query.setParameter("id", revisionId);
    query.setParameter("value", ciphertext);
    query.executeUpdate();
  }

  /** 追加一条提供方 revision 快照，对照 Python {@code _record_provider_revision}。 */
  public void insertRevision(
      UUID providerId,
      int providerVersion,
      String providerType,
      String apiBaseUrl,
      String apiStyle,
      byte[] headersCiphertext,
      String modelConfigsJson,
      byte[] apiKeyCiphertext,
      String apiKeyMask,
      UUID createdBy) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO model_provider_revisions (id, provider_id, provider_version,"
                + " provider_type, api_base_url, api_style, headers_ciphertext, model_configs,"
                + " api_key_ciphertext, api_key_mask, created_by)"
                + " VALUES (gen_random_uuid(), :providerId, :providerVersion, :providerType,"
                + " :apiBaseUrl, :apiStyle, :headers, CAST(:modelConfigs AS jsonb), :apiKey,"
                + " :apiKeyMask, :createdBy)");
    query.setParameter("providerId", providerId);
    query.setParameter("providerVersion", providerVersion);
    query.setParameter("providerType", providerType);
    query.setParameter("apiBaseUrl", apiBaseUrl);
    query.setParameter("apiStyle", apiStyle);
    query.setParameter("headers", headersCiphertext);
    query.setParameter("modelConfigs", modelConfigsJson);
    query.setParameter("apiKey", apiKeyCiphertext);
    query.setParameter("apiKeyMask", apiKeyMask);
    query.setParameter("createdBy", createdBy);
    query.executeUpdate();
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
