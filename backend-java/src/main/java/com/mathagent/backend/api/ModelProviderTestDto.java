/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelProviderTestDto.java）。
 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import com.fasterxml.jackson.databind.annotation.JsonSerialize;
import java.time.OffsetDateTime;

/**
 * 连接测试结果，对照 Python {@code ModelProviderTestResponse}。
 *
 * <p>形状很小，**不是** provider 响应。{@code probeKind} 必须回传：provider 级测试没有固定口径 （有向量绑定就测
 * /embeddings，只有切题绑定就测 /chat/completions，完全没有绑定时退到 /models）， 调用方需要知道这次到底测了哪种能力，才能把失败原因解释清楚。
 */
@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ModelProviderTestDto(
    String status,
    long latencyMs,
    @JsonSerialize(using = ModelProviderDto.PydanticTimestamp.class) OffsetDateTime testedAt,
    int version,
    String probeKind,
    String purpose,
    String modelName,
    String failureReason) {}
