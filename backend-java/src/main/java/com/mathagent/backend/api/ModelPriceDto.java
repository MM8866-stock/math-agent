/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelPriceDto.java）。 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import com.fasterxml.jackson.databind.annotation.JsonSerialize;
import java.time.OffsetDateTime;
import java.util.UUID;

/**
 * 单价写入结果，对照 Python {@code ModelPriceResponse}。
 *
 * <p>单价是十进制字符串（元 / 百万 token），{@code null} 表示未定价；{@code backfilled} 是本次 补算的历史调用条数 ——
 * 改价不会改写已计价的历史，只补此前无价可算的行。
 */
@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ModelPriceDto(
    UUID providerModelId,
    UUID providerId,
    String model,
    String inputPrice,
    String outputPrice,
    @JsonSerialize(using = ModelProviderDto.PydanticTimestamp.class) OffsetDateTime priceUpdatedAt,
    int backfilled) {}
