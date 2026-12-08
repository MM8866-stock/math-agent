/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/ModelBindingQueries.java）。
 */
package com.mathagent.backend.persistence;

import com.mathagent.backend.api.ModelBindingPurposeDto;
import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.sql.Timestamp;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/** 模型绑定与向量重建任务的只读查询，对照 Python {@code list_model_bindings}。 */
@Repository
public class ModelBindingQueries {
  private final EntityManager em;

  /** 注入 JPA EntityManager；语句都在调用方事务内执行。 */
  public ModelBindingQueries(EntityManager em) {
    this.em = em;
  }

  /** 单条绑定；不存在返回 null。 */
  public ModelBindingEntity binding(UUID bindingId) {
    return em.find(ModelBindingEntity.class, bindingId);
  }

  /** 指定用途的全部绑定，按 {@code config_version} 降序 —— 与 Python 的排序键一致。 */
  public List<ModelBindingEntity> bindings(List<String> purposes) {
    if (purposes.isEmpty()) return List.of();
    StringBuilder markers = new StringBuilder();
    for (int index = 0; index < purposes.size(); index++) {
      if (index > 0) markers.append(',');
      markers.append(":purpose").append(index);
    }
    Query query =
        em.createQuery(
            "SELECT b FROM ModelBindingEntity b WHERE b.purpose IN ("
                + markers
                + ") ORDER BY b.configVersion DESC",
            ModelBindingEntity.class);
    for (int index = 0; index < purposes.size(); index++) {
      query.setParameter("purpose" + index, purposes.get(index));
    }
    return query.getResultList();
  }

  /** 按用途分组，保持传入顺序；没有绑定的用途也要出现（空列表）。 */
  public Map<String, List<ModelBindingEntity>> groupByPurpose(
      List<String> purposes, List<ModelBindingEntity> bindings) {
    Map<String, List<ModelBindingEntity>> grouped = new LinkedHashMap<>();
    for (String purpose : purposes) grouped.put(purpose, new ArrayList<>());
    for (ModelBindingEntity binding : bindings) {
      grouped.computeIfAbsent(binding.getPurpose(), key -> new ArrayList<>()).add(binding);
    }
    return grouped;
  }

  /**
   * 这批绑定里最新的一条重建任务，按 {@code (created_at DESC, id DESC)} 取第一条。
   *
   * <p>Python 用 {@code new_binding_id.in_(...)}} 过滤，即「以这批绑定为目标的最近一次重建」， 而不是「发起自这批绑定的」。
   */
  public EmbeddingRebuildJobEntity latestRebuild(List<UUID> bindingIds) {
    if (bindingIds.isEmpty()) return null;
    StringBuilder markers = new StringBuilder();
    for (int index = 0; index < bindingIds.size(); index++) {
      if (index > 0) markers.append(',');
      markers.append(":binding").append(index);
    }
    Query query =
        em.createQuery(
                "SELECT j FROM EmbeddingRebuildJobEntity j WHERE j.newBindingId IN ("
                    + markers
                    + ") ORDER BY j.createdAt DESC, j.id DESC",
                EmbeddingRebuildJobEntity.class)
            .setMaxResults(1);
    for (int index = 0; index < bindingIds.size(); index++) {
      query.setParameter("binding" + index, bindingIds.get(index));
    }
    List<EmbeddingRebuildJobEntity> rows = query.getResultList();
    return rows.isEmpty() ? null : rows.get(0);
  }

  /** 批量加载一批绑定对应的已审批备用降级模型摘要，对照 Python {@code _load_fallback_map}。 */
  public Map<UUID, ModelBindingPurposeDto.ModelBindingFallbackDto> fallbacksByBindingIds(
      List<UUID> bindingIds) {
    if (bindingIds == null || bindingIds.isEmpty()) return Map.of();
    StringBuilder markers = new StringBuilder();
    for (int index = 0; index < bindingIds.size(); index++) {
      if (index > 0) markers.append(',');
      markers.append(":binding").append(index);
    }
    Query query =
        em.createNativeQuery(
            "SELECT f.binding_id, r.provider_id, f.provider_revision_id, p.display_name,"
                + " f.model_name, f.approved_at"
                + " FROM model_binding_fallbacks f"
                + " LEFT JOIN model_provider_revisions r ON r.id = f.provider_revision_id"
                + " LEFT JOIN model_providers p ON p.id = r.provider_id"
                + " WHERE f.binding_id IN ("
                + markers
                + ")");
    for (int index = 0; index < bindingIds.size(); index++) {
      query.setParameter("binding" + index, bindingIds.get(index));
    }
    Map<UUID, ModelBindingPurposeDto.ModelBindingFallbackDto> result = new LinkedHashMap<>();
    for (Object raw : query.getResultList()) {
      Object[] row = (Object[]) raw;
      UUID bindingId = (UUID) row[0];
      UUID providerId = row[1] != null ? (UUID) row[1] : (UUID) row[2];
      String providerName = row[3] != null ? String.valueOf(row[3]) : "服务商不可用";
      String modelName = String.valueOf(row[4]);
      OffsetDateTime approvedAt = toOffsetDateTime(row[5]);
      result.put(
          bindingId,
          new ModelBindingPurposeDto.ModelBindingFallbackDto(
              bindingId, providerId, providerName, modelName, approvedAt));
    }
    return result;
  }

  /** 读取单条绑定的已审批备用降级模型摘要；未配置返回 null。 */
  public ModelBindingPurposeDto.ModelBindingFallbackDto fallbackOf(UUID bindingId) {
    return fallbacksByBindingIds(List.of(bindingId)).get(bindingId);
  }

  private static OffsetDateTime toOffsetDateTime(Object raw) {
    if (raw == null) return null;
    if (raw instanceof OffsetDateTime dt) return dt;
    if (raw instanceof Instant instant) return instant.atOffset(ZoneOffset.UTC);
    if (raw instanceof Timestamp ts) return ts.toInstant().atOffset(ZoneOffset.UTC);
    return OffsetDateTime.parse(String.valueOf(raw));
  }
}
