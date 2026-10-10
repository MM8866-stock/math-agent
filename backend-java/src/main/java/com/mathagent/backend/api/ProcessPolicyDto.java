/** 模块职责：流程设置的公开版本化响应，不含绑定 ID 或密钥。 */
package com.mathagent.backend.api;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.databind.annotation.JsonSerialize;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;

public record ProcessPolicyDto(
    String purpose,
    int version,
    Map<String, Object> parameters,
    @JsonProperty("editable_fields") List<String> editableFields,
    @JsonProperty("fixed_parameters") Map<String, Object> fixedParameters,
    @JsonProperty("initialization_source") String initializationSource,
    @JsonProperty("created_at") @JsonSerialize(using = ModelProviderDto.PydanticTimestamp.class)
        OffsetDateTime createdAt) {}
