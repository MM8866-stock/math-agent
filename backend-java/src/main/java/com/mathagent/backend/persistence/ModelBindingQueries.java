/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/ModelBindingQueries.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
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
}
