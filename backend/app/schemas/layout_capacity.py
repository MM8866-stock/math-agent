"""显式定位容量恢复的乐观锁请求，目标容量固定为受批准的统一上限。"""

import uuid

from pydantic import BaseModel, ConfigDict, Field

from app.services.imports.limits import MAX_LAYOUT_INPUT_CHARS


class LayoutCapacityRecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: uuid.UUID
    expected_source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$", strict=True)
    expected_binding_id: uuid.UUID
    expected_config_version: int = Field(ge=1, strict=True)
    expected_max_input_chars: int = Field(ge=1000, lt=MAX_LAYOUT_INPUT_CHARS, strict=True)
    target_binding_id: uuid.UUID
    target_config_version: int = Field(ge=1, strict=True)
