/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelBindingActivateDto.java）。
 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import java.util.UUID;

/**
 * 启用绑定的响应，对照 Python {@code activate_model_binding} 对话分支的返回体。
 *
 * <p>形状很小：{@code binding_id}、{@code activated} 与 {@code rebuild}。对话补全分支没有重建任务， {@code rebuild} 恒为
 * null —— 但字段必须出现（Python 侧是显式 {@code None}），前端据此判断「有没有要轮询的重建」。
 */
@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ModelBindingActivateDto(UUID bindingId, boolean activated, Object rebuild) {}
