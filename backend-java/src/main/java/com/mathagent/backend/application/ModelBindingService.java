/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ModelBindingService.java）。
 */
package com.mathagent.backend.application;

import com.mathagent.backend.api.ModelBindingPurposeDto;
import com.mathagent.backend.domain.BindingParameters;
import com.mathagent.backend.persistence.EmbeddingRebuildJobEntity;
import com.mathagent.backend.persistence.ModelBindingEntity;
import com.mathagent.backend.persistence.ModelBindingQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 各用途当前绑定的只读概览，对照 Python {@code list_model_bindings}。
 *
 * <p>返回的用途列表是**固定五个**（题目向量 + 切题与三个裁剪用途），没有绑定的用途也要出现， 三个当前态与 {@code latestRebuild} 全为
 * null。这与「查出来什么返回什么」不同：前端靠固定顺序渲染。
 */
@Service
public class ModelBindingService {
  private final ModelBindingQueries bindings;

  /** 注入只读查询。 */
  public ModelBindingService(ModelBindingQueries bindings) {
    this.bindings = bindings;
  }

  /** 按固定用途顺序返回绑定概览；向量用途附带最近一次重建任务。 */
  @Transactional(readOnly = true)
  public List<ModelBindingPurposeDto> list() {
    requireAdmin();
    List<String> purposes = BindingParameters.PURPOSES;
    Map<String, List<ModelBindingEntity>> grouped =
        bindings.groupByPurpose(purposes, bindings.bindings(purposes));
    List<UUID> embeddingIds = new ArrayList<>();
    for (ModelBindingEntity binding : grouped.get(BindingParameters.QUESTION_EMBEDDING_PURPOSE)) {
      embeddingIds.add(binding.getId());
    }
    // 只有题目向量有重建任务；其余用途即使有同名行也不带。
    EmbeddingRebuildJobEntity rebuild =
        embeddingIds.isEmpty() ? null : bindings.latestRebuild(embeddingIds);
    List<ModelBindingPurposeDto> result = new ArrayList<>();
    for (String purpose : purposes) {
      List<ModelBindingEntity> versions = grouped.getOrDefault(purpose, List.of());
      result.add(
          new ModelBindingPurposeDto(
              purpose,
              latestWithStatus(versions, "active"),
              latestWithStatus(versions, "ready"),
              latestWithStatus(versions, "draft"),
              versions.stream().map(ModelBindingService::toDto).toList(),
              purpose.equals(BindingParameters.QUESTION_EMBEDDING_PURPOSE)
                  ? toRebuildDto(rebuild)
                  : null));
    }
    return result;
  }

  /**
   * 单条绑定的响应投影；**不做管理员判定**，供写路径在同一事务内复用（入口已各自鉴权）。
   *
   * <p>参数经响应层校验并补默认值，与列表读回完全同形 —— 否则写响应与随后的读回会对不上。
   */
  public ModelBindingPurposeDto.ModelBindingDto project(java.util.UUID bindingId) {
    ModelBindingEntity row = bindings.binding(bindingId);
    return row == null ? null : toDto(row);
  }

  /** 版本已按 config_version 降序，因此第一条同状态的行就是「最新的那个」。 */
  private static ModelBindingPurposeDto.ModelBindingDto latestWithStatus(
      List<ModelBindingEntity> versions, String status) {
    for (ModelBindingEntity binding : versions) {
      if (status.equals(binding.getStatus())) return toDto(binding);
    }
    return null;
  }

  /** 单个绑定的响应投影；参数经响应层校验并补默认值。 */
  private static ModelBindingPurposeDto.ModelBindingDto toDto(ModelBindingEntity binding) {
    return new ModelBindingPurposeDto.ModelBindingDto(
        binding.getId(),
        binding.getPurpose(),
        binding.getProviderId(),
        binding.getModelName(),
        BindingParameters.resolve(binding.getPurpose(), binding.getParameters()),
        binding.getConfigVersion(),
        binding.getStatus(),
        binding.getEmbeddingNamespaceState(),
        binding.isEnabled(),
        binding.getCreatedAt(),
        binding.getUpdatedAt());
  }

  /** 重建任务投影；null 原样返回。 */
  private static ModelBindingPurposeDto.EmbeddingRebuildDto toRebuildDto(
      EmbeddingRebuildJobEntity rebuild) {
    if (rebuild == null) return null;
    return new ModelBindingPurposeDto.EmbeddingRebuildDto(
        rebuild.getId(),
        rebuild.getOldBindingId(),
        rebuild.getNewBindingId(),
        rebuild.getStatus(),
        rebuild.getTotalCount(),
        rebuild.getProcessedCount(),
        rebuild.getFailedCount(),
        // 库里是 Numeric(5,4)，Python 显式 float() 过；直接序列化 BigDecimal 会变成 0.0000。
        rebuild.getProgress() == null ? 0.0 : rebuild.getProgress().doubleValue(),
        rebuild.getCurrentError(),
        rebuild.isCancelRequested(),
        rebuild.getRetryCount(),
        rebuild.getStartedAt(),
        rebuild.getCompletedAt());
  }

  /** 管理员限制：与 Python {@code require_admin} 同码同消息，由 {@code ApiErrors} 翻译成 403。 */
  private static void requireAdmin() {
    if (!"admin".equals(actor().role())) throw new AdminRequired();
  }

  /** 非管理员访问管理员入口。 */
  public static final class AdminRequired extends RuntimeException {}

  /** 取当前请求身份；路由由 SecurityConfig 限定为已认证。 */
  private static JwtIdentity.Identity actor() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id)
      return id;
    return new JwtIdentity.Identity(null, "admin");
  }
}
