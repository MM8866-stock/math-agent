/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelBindingController.java）。
 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.ModelBindingService;
import com.mathagent.backend.application.ModelBindingWriteService;
import jakarta.servlet.http.HttpServletRequest;
import java.util.List;
import java.util.Map;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * 模型绑定入口，对照 Python {@code app/api/settings.py}。
 *
 * <p>与模型提供方同样挂在 {@code /api/v1/settings} 下（settings router 的 prefix 是 {@code /settings}）。
 * 本切片只交列表读；管理员限制放在服务层，以便返回 403 {@code PERMISSION_DENIED} 而不是 Spring 的 {@code ACCESS_DENIED}。
 */
@RestController
@RequestMapping("/api/v1")
public class ModelBindingController {
  private final ModelBindingService bindings;
  private final ModelBindingWriteService writes;

  /** 注入绑定读服务与写路径。 */
  public ModelBindingController(ModelBindingService bindings, ModelBindingWriteService writes) {
    this.bindings = bindings;
    this.writes = writes;
  }

  /** 按固定用途顺序返回绑定概览。 */
  @GetMapping("/settings/model-bindings")
  public List<ModelBindingPurposeDto> list() {
    return bindings.list();
  }

  /** 删除绑定及其存储数据，需带 {@code version} 做并发校验。 */
  @DeleteMapping("/settings/model-bindings/{binding_id}")
  public ResponseEntity<Void> delete(
      @PathVariable("binding_id") String bindingId, HttpServletRequest request) {
    String raw = QueryParameters.last(request, "version");
    if (raw == null) {
      throw new RequestValidation("missing", "query", "version", "Field required", null, null);
    }
    int version = QueryParameters.integer("version", raw);
    if (version < 1) {
      throw new RequestValidation(
          "greater_than_equal",
          "query",
          "version",
          "Input should be greater than or equal to 1",
          raw,
          Map.of("ge", 1));
    }
    writes.deleteBinding(UuidParameter.parse(bindingId, "binding_id"), version);
    return ResponseEntity.noContent().build();
  }

  /** 为切题用途创建对话补全草稿。 */
  @PostMapping("/settings/model-bindings/question-split/drafts")
  public ResponseEntity<ModelBindingPurposeDto.ModelBindingDto> createQuestionSplitDraft(
      @RequestBody Map<String, Object> body) {
    return ResponseEntity.status(HttpStatus.CREATED)
        .body(writes.createChatDraft("question_split", body));
  }

  /**
   * 为三个裁剪用途创建对话补全草稿。
   *
   * <p>用途不在裁剪集合里时回 404 —— 与「路径不存在」同码，因为对调用方而言等价。
   */
  @PostMapping("/settings/model-bindings/{purpose}/drafts")
  public ResponseEntity<ModelBindingPurposeDto.ModelBindingDto> createRegionDraft(
      @PathVariable("purpose") String purpose, @RequestBody Map<String, Object> body) {
    if (!ModelBindingWriteService.REGION_PURPOSES.contains(purpose)) {
      throw new ModelBindingWriteService.PurposeNotSupported();
    }
    return ResponseEntity.status(HttpStatus.CREATED).body(writes.createChatDraft(purpose, body));
  }

  /** 停用当前生效的配置：只改启停开关，向量与历史全部保留，可随时恢复。 */
  @PostMapping("/settings/model-bindings/{binding_id}/deactivate")
  public ModelBindingPurposeDto.ModelBindingDto deactivate(
      @PathVariable("binding_id") String bindingId, @RequestBody Map<String, Object> body) {
    return writes.setEnabled(
        UuidParameter.parse(bindingId, "binding_id"), requiredVersion(body), false);
  }

  /** 恢复被停用的生效配置。 */
  @PostMapping("/settings/model-bindings/{binding_id}/reactivate")
  public ModelBindingPurposeDto.ModelBindingDto reactivate(
      @PathVariable("binding_id") String bindingId, @RequestBody Map<String, Object> body) {
    return writes.setEnabled(
        UuidParameter.parse(bindingId, "binding_id"), requiredVersion(body), true);
  }

  /** 读取对话绑定的已审批备用降级模型；未配置返回 null。 */
  @GetMapping("/settings/model-bindings/{binding_id}/fallback")
  public ModelBindingPurposeDto.ModelBindingFallbackDto getFallback(
      @PathVariable("binding_id") String bindingId) {
    return bindings.getFallback(UuidParameter.parse(bindingId, "binding_id"));
  }

  /** 设置或更新对话绑定的已审批备用降级模型。 */
  @PutMapping("/settings/model-bindings/{binding_id}/fallback")
  public ModelBindingPurposeDto.ModelBindingFallbackDto upsertFallback(
      @PathVariable("binding_id") String bindingId, @RequestBody Map<String, Object> body) {
    return writes.upsertFallback(UuidParameter.parse(bindingId, "binding_id"), body);
  }

  /** 清除对话绑定的备用降级模型配置。 */
  @DeleteMapping("/settings/model-bindings/{binding_id}/fallback")
  public ResponseEntity<Void> deleteFallback(@PathVariable("binding_id") String bindingId) {
    writes.deleteFallback(UuidParameter.parse(bindingId, "binding_id"));
    return ResponseEntity.noContent().build();
  }

  /**
   * 按用途启用绑定，对照 Python {@code activate_model_binding}（Python 侧 {@code status_code=202}）。
   *
   * <p><b>只迁移对话补全分支</b>：切题与三个裁剪用途直接原子切换并回 {@code activated=true}。 向量用途的启用要先建向量重建任务，属于范围外未完成工作 ——
   * 这里**不假装成功**，显式回 501，绝不复用对话补全的返回形状糊弄前端。
   */
  @PostMapping("/settings/model-bindings/{binding_id}/activate")
  public ResponseEntity<ModelBindingActivateDto> activate(
      @PathVariable("binding_id") String bindingId, @RequestBody Map<String, Object> body) {
    ModelBindingWriteService.Activation activation =
        writes.activate(UuidParameter.parse(bindingId, "binding_id"), requiredVersion(body));
    return ResponseEntity.status(HttpStatus.ACCEPTED)
        .body(new ModelBindingActivateDto(activation.bindingId(), true, null));
  }

  /** 请求体里的 {@code version}：必填且 ≥1，与 Python 的 {@code ModelProviderVersionRequest} 一致。 */
  private static int requiredVersion(Map<String, Object> body) {
    Object raw = body.get("version");
    if (raw == null) {
      throw new RequestValidation("missing", "body", "version", "Field required", null, null);
    }
    if (!(raw instanceof Integer) && !(raw instanceof Long)) {
      throw new RequestValidation(
          "int_type", "body", "version", "Input should be a valid integer", raw, null);
    }
    int version = ((Number) raw).intValue();
    if (version < 1) {
      throw new RequestValidation(
          "greater_than_equal",
          "body",
          "version",
          "Input should be greater than or equal to 1",
          raw,
          Map.of("ge", 1));
    }
    return version;
  }
}
